"""Text of the article a Hacker News story links to.

HN only gives a title, so without this the classifier, search and MCP readers have nothing
else to work with. Runs after the seen filter instead of inside the extractors: those poll
every 15-30 minutes and would download the same articles again each time.
"""

from __future__ import annotations

import asyncio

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

# URL -> article text, or None if it could not be read. The seen filter only knows stored
# items: a story the LLM rejects comes back on every poll until it leaves the lookback window.
_cache: dict[str, str | None] = {}


def _readable_text(raw_html: str | bytes) -> str:
    """Return the main text of an HTML page (CPU-bound)."""
    # Lazy: readability is only installed with the [pipeline] extra.
    from readability import Document

    from src.extractors.webscraper import _html_to_text

    return _html_to_text(Document(raw_html).summary())


async def _fetch_article(client: httpx.AsyncClient, url: str) -> str:
    """Download ``url`` and return its article text; raises if there is none."""
    async with asyncio.timeout(_TIMEOUT_SECONDS):
        response = await safe_get(client, url, max_bytes=_MAX_HTML_BYTES)
        response.raise_for_status()
        content_type = response.headers.get("content-type", "")
        if "html" not in content_type:
            raise ValueError(f"not an HTML page: {content_type!r}")
        # Without a charset in the header, readability finds it in the bytes (<meta>).
        raw_html = response.text if response.charset_encoding else response.content
        text = await asyncio.to_thread(_readable_text, raw_html)

    text = text.replace("\x00", "")[:MAX_ARTICLE_CHARS].strip()
    if len(text) < _MIN_ARTICLE_CHARS:
        raise ValueError(f"no readable article: {len(text)} chars")
    return text


async def fetch_article_texts(items: list[ExtractedItem]) -> None:
    """Set ``article_text`` on the HN stories that link to a readable page.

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
    texts = {url: _cache[url] for url in pending if url in _cache}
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
                    texts[url] = await _fetch_article(client, url)
                except Exception as exc:
                    texts[url] = None
                    logger.warning(
                        "article_fetch_failed", url=url, error=str(exc) or type(exc).__name__
                    )
            # An overlapping run may have read it already: do not replace text with a failure.
            _cache[url] = texts[url] or _cache.get(url)

        await asyncio.gather(*[_fetch(url) for url in to_fetch])

    while len(_cache) > _CACHE_SIZE:
        del _cache[next(iter(_cache))]

    for url, linked_items in pending.items():
        if text := texts[url]:
            for item in linked_items:
                item.article_text = text

    logger.info(
        "article_fetch_complete",
        stories=len(pending),
        fetched=len(to_fetch),
        with_text=sum(text is not None for text in texts.values()),
    )
