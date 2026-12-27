"""Text and publication date of the page a Hacker News story links to.

HN only gives a title, so without this the classifier, search and MCP readers have nothing
else to work with. The date tells an old page submitted again from today's news. Runs after
the seen filter instead of inside the extractors: those poll every 15-30 minutes and would
download the same articles again each time.
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime
from typing import NamedTuple

import httpx

from src.core.logging import get_logger
from src.core.ssrf import safe_get
from src.extractors.base import ExtractedItem

logger = get_logger(__name__)

MAX_ARTICLE_CHARS = 50_000  # also keeps full_text far from the 1 MB tsvector limit
_MIN_ARTICLE_CHARS = 200  # shorter results are cookie notices, "enable JavaScript", etc.
_MAX_HTML_BYTES = 2 * 1024 * 1024
_TIMEOUT_SECONDS = 20.0  # whole article, redirects and parsing included
_CONCURRENCY = 8
_CACHE_SIZE = 256
_HN_PREFIXES = ("https://news.ycombinator.com/", "http://news.ycombinator.com/")

# Dates a page declares as its own. <time> and the visible text are left out: they are often
# the dates of related articles.
_JSON_LD_DATE = re.compile(r'"datePublished"\s*:\s*"([^"]+)"')
# OpenAI declares neither of the standard ones, only this field in the page's escaped JSON.
_OPENAI_DATE = re.compile(rb'publicationDateText\\*":\s*\\*"([A-Z][a-z]+ \d{1,2}, \d{4})')
_FIRST_WEB_YEAR = 1995


class _Page(NamedTuple):
    """What could be read from a linked page."""

    text: str | None = None
    published_at: datetime | None = None


# URL -> page, empty if it could not be read. The seen filter only knows stored
# items: a story the LLM rejects comes back on every poll until it leaves the lookback window.
_cache: dict[str, _Page] = {}


def _readable_text(raw_html: str | bytes) -> str:
    """Return the main text of an HTML page (CPU-bound)."""
    # Lazy: readability is only installed with the [pipeline] extra.
    from readability import Document

    from src.extractors.webscraper import _html_to_text

    return _html_to_text(Document(raw_html).summary())


def _parse_date(value: str) -> datetime | None:
    """Parse an ISO 8601 or "March 14, 2023" date; UTC if it has no timezone.

    None if it is not a date or it is a placeholder such as 1970-01-01 or 0001-01-01.
    """
    try:
        if value[:1].isalpha():
            parsed = datetime.strptime(f"{value} +0000", "%B %d, %Y %z")
        else:
            parsed = datetime.fromisoformat(value.strip())
        parsed = (parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)).astimezone(UTC)
    except (ValueError, OverflowError):
        return None
    return parsed if parsed.year >= _FIRST_WEB_YEAR else None


def _publication_date(raw_html: bytes) -> datetime | None:
    """Return the date the page says it was published, if it says so (CPU-bound).

    With several dates, the latest: a doubt must not make a new page look old.
    """
    from lxml import html as lxml_html  # lazy, like readability

    tree = lxml_html.fromstring(raw_html)
    found = [str(v) for v in tree.xpath('//meta[@property="article:published_time"]/@content')]
    for script in tree.xpath('//script[@type="application/ld+json"]/text()'):
        found += _JSON_LD_DATE.findall(str(script))
    found += [match.decode() for match in _OPENAI_DATE.findall(raw_html)]
    return max((date for value in found if (date := _parse_date(value))), default=None)


async def _fetch_page(client: httpx.AsyncClient, url: str) -> _Page:
    """Download ``url`` and read its text and date; raises if it is not a usable page."""
    async with asyncio.timeout(_TIMEOUT_SECONDS):
        response = await safe_get(client, url, max_bytes=_MAX_HTML_BYTES)
        response.raise_for_status()
        content_type = response.headers.get("content-type", "")
        if "html" not in content_type:
            raise ValueError(f"not an HTML page: {content_type!r}")
        # Without a charset in the header, readability finds it in the bytes (<meta>).
        raw_html = response.text if response.charset_encoding else response.content
        try:
            published_at = await asyncio.to_thread(_publication_date, response.content)
        except Exception as exc:  # unparseable markup must not cost the text
            logger.warning("article_date_failed", url=url, error=str(exc) or type(exc).__name__)
            published_at = None
        if published_at is None:
            logger.info("article_date_not_found", url=url)
        try:
            text = await asyncio.to_thread(_readable_text, raw_html)
            text = text.replace("\x00", "")[:MAX_ARTICLE_CHARS].strip()
            if len(text) < _MIN_ARTICLE_CHARS:
                raise ValueError(f"no readable article: {len(text)} chars")
        except Exception as exc:  # nor the other way round
            _log_failure(url, exc)
            return _Page(published_at=published_at)
    return _Page(text, published_at)


def _log_failure(url: str, exc: Exception) -> None:
    logger.warning("article_fetch_failed", url=url, error=str(exc) or type(exc).__name__)


async def fetch_article_texts(items: list[ExtractedItem]) -> None:
    """Set ``article_text`` on the HN stories that link to a readable page.

    If the page declares its publication date, it goes to ``metadata["page_published_at"]``;
    ``published_at`` stays the time of the submission (ADR-011).
    An article that cannot be read is logged and leaves its item as it was.
    """
    pending: dict[str, list[ExtractedItem]] = {}
    for item in items:
        # No URL parsing here: it raises on malformed URLs, and that must only cost one item.
        if item.source == "hackernews" and item.url and not item.url.startswith(_HN_PREFIXES):
            pending.setdefault(item.url, []).append(item)
    if not pending:
        return

    to_fetch = [url for url in pending if url not in _cache]
    pages = {url: _cache[url] for url in pending if url in _cache}
    semaphore = asyncio.Semaphore(_CONCURRENCY)

    # Client settings required by safe_get.
    async with httpx.AsyncClient(
        timeout=10,
        follow_redirects=False,
        trust_env=False,
        headers={"User-Agent": "ai-news-platform/1.0 (+https://pguerrero.me)"},
    ) as client:

        async def _fetch(url: str) -> None:
            async with semaphore:
                try:
                    page = await _fetch_page(client, url)
                except Exception as exc:
                    page = _Page()
                    _log_failure(url, exc)
            # An overlapping run may have read it already: do not replace data with a failure.
            known = _cache.get(url, _Page())
            page = _Page(page.text or known.text, page.published_at or known.published_at)
            pages[url] = _cache[url] = page

        await asyncio.gather(*[_fetch(url) for url in to_fetch])

    while len(_cache) > _CACHE_SIZE:
        del _cache[next(iter(_cache))]

    for url, linked_items in pending.items():
        page = pages[url]
        for item in linked_items:
            if page.text:
                item.article_text = page.text
            if page.published_at:
                item.metadata["page_published_at"] = page.published_at.isoformat()

    logger.info(
        "article_fetch_complete",
        stories=len(pending),
        fetched=len(to_fetch),
        with_text=sum(page.text is not None for page in pages.values()),
        with_date=sum(page.published_at is not None for page in pages.values()),
    )
