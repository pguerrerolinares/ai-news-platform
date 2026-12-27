"""Generic RSS extractor for curated blog feeds.

Fetches posts from trusted RSS feeds (OpenAI blog, Google AI blog,
HuggingFace blog, etc.), applies a 48-hour lookback window,
cleans HTML content, and deduplicates by URL.

No keyword filtering is applied since these are trusted sources.
"""

from __future__ import annotations

import asyncio
import hashlib
import html
from datetime import UTC, datetime, timedelta
from itertools import chain, zip_longest
from urllib.parse import urlparse

import feedparser
import httpx

from src.core.config import get_settings
from src.core.logging import get_logger
from src.core.metrics import extractor_duration_seconds
from src.core.ssrf import safe_get
from src.core.text_utils import extract_feed_author, strip_html
from src.extractors._common import (
    parse_feed,
    parse_feed_date,
    raise_if_all_failed,
    record_extraction,
)
from src.extractors.base import BaseExtractor, ExtractedItem

logger = get_logger(__name__)

# Whole-feed limit. httpx's timeout is per read, so a feed that drips bytes would
# otherwise hold up every source that runs in the same tier.
_FEED_TIMEOUT_SECONDS = 60


def _newest_first(items: list[ExtractedItem]) -> list[ExtractedItem]:
    return sorted(
        items, key=lambda x: x.published_at or datetime.min.replace(tzinfo=UTC), reverse=True
    )


class RSSExtractor(BaseExtractor):
    """Extracts posts from curated RSS/Atom feeds."""

    def __init__(self) -> None:
        # Conditional request headers per feed URL.
        # Bounded in practice: only curated feeds from settings (typically <20).
        # Resets on process restart.
        self._etag_cache: dict[str, dict[str, str]] = {}

    @property
    def source_name(self) -> str:
        return "rss"

    async def extract(self, since_hours: int = 48) -> list[ExtractedItem]:
        """Extract recent posts from all configured RSS feeds.

        Uses a 48-hour lookback window by default (since trusted sources
        may not post daily). No keyword filtering is applied.
        """
        settings = get_settings()
        feeds = settings.rss_feeds_list
        max_items = settings.max_items_per_source

        cutoff = datetime.now(tz=UTC) - timedelta(hours=since_hours)
        seen_urls: set[str] = set()
        errors: list[Exception] = []

        with extractor_duration_seconds.labels(source=self.source_name).time():
            sem = asyncio.Semaphore(5)

            async def _fetch_one(feed_url: str) -> list[ExtractedItem]:
                async with sem:
                    try:
                        async with asyncio.timeout(_FEED_TIMEOUT_SECONDS):
                            return await self._fetch_feed(client, feed_url, cutoff, seen_urls)
                    except Exception as exc:
                        errors.append(exc)
                        logger.warning(
                            "rss_fetch_failed",
                            feed_url=feed_url,
                            error=str(exc) or type(exc).__name__,
                        )
                        return []

            # follow_redirects=False: safe_get re-validates every redirect hop
            # against assert_safe_url to prevent SSRF via a 3xx to a private IP.
            async with httpx.AsyncClient(
                timeout=30,
                follow_redirects=False,
                trust_env=False,
                headers={"User-Agent": "AI-News-Platform/1.0"},
            ) as client:
                results = await asyncio.gather(*[_fetch_one(url) for url in feeds])

        raise_if_all_failed(errors, len(feeds), "RSS feeds")

        # Feeds take turns to fill the cap, so a prolific one cannot crowd out the rest.
        turns = zip_longest(*map(_newest_first, results))
        items = _newest_first([i for i in chain.from_iterable(turns) if i is not None][:max_items])

        record_extraction(logger, self.source_name, items, feeds=len(feeds))

        return items

    async def _fetch_feed(
        self,
        client: httpx.AsyncClient,
        feed_url: str,
        cutoff: datetime,
        seen_urls: set[str],
    ) -> list[ExtractedItem]:
        """Fetch and parse a single RSS/Atom feed."""
        resp = await safe_get(client, feed_url, headers=self._etag_cache.get(feed_url, {}))

        # 304 Not Modified: feed unchanged since last fetch
        if resp.status_code == 304:
            logger.info("rss_feed_unchanged", feed_url=feed_url)
            return []

        resp.raise_for_status()

        feed = await parse_feed(resp.text)
        source_name = self._get_source_name(feed, feed_url)
        items: list[ExtractedItem] = []

        for entry in feed.entries:
            # Get entry URL for dedup
            entry_url = entry.get("link", "") or ""
            if not entry_url:
                continue

            # Dedup by URL
            if entry_url in seen_urls:
                continue
            seen_urls.add(entry_url)

            # 48h lookback window
            published = parse_feed_date(entry)
            if published and published < cutoff:
                continue

            raw_title = html.unescape(entry.get("title", ""))
            title = self._clean_google_news_title(raw_title, entry)
            text = self._extract_text(entry)
            tags = self._extract_tags(entry)

            url_hash = hashlib.sha256(entry_url.encode()).hexdigest()[:16]

            items.append(
                ExtractedItem(
                    title=title,
                    source=self.source_name,
                    url=entry_url,
                    text=text,
                    author=extract_feed_author(entry) or "unknown",
                    published_at=published,
                    score=0,
                    metadata={
                        "feed_url": feed_url,
                        "source_name": source_name,
                        "tags": tags,
                        "rss_id": f"rss-{url_hash}",
                    },
                )
            )

        # Store conditional request headers for next fetch. Last step on purpose: a feed
        # that fails or times out before this must not answer 304 on the next poll.
        new_cache: dict[str, str] = {}
        if resp.headers.get("etag"):
            new_cache["If-None-Match"] = resp.headers["etag"]
        if resp.headers.get("last-modified"):
            new_cache["If-Modified-Since"] = resp.headers["last-modified"]
        if new_cache:
            self._etag_cache[feed_url] = new_cache

        return items

    @staticmethod
    def _clean_google_news_title(title: str, entry: dict) -> str:
        """Strip ' - Source' suffix added by Google News RSS feeds.

        Google News appends the publisher name to article titles,
        e.g. 'Introducing Stitch - blog.google'. We strip it to improve
        title-similarity dedup and keep titles consistent with direct feeds.
        """
        # Google News entries have a <source> element with the publisher name
        source_name = ""
        if hasattr(entry, "source") and (
            hasattr(entry.source, "title") or isinstance(entry.source, dict)
        ):
            source_name = entry.source.get("title", "") or ""

        if source_name and title.endswith(f" - {source_name}"):
            return title[: -(len(source_name) + 3)]
        return title

    @staticmethod
    def _get_source_name(feed: feedparser.FeedParserDict, feed_url: str) -> str:
        """Extract a human-readable source name from the feed or URL."""
        if hasattr(feed, "feed") and hasattr(feed.feed, "title") and feed.feed.title:
            return feed.feed.title
        # Fallback to domain
        parsed = urlparse(feed_url)
        return parsed.netloc or feed_url

    @staticmethod
    def _extract_text(entry: dict) -> str:
        """Extract and clean text content from an entry."""
        # Try content field first (Atom feeds)
        if hasattr(entry, "content") and entry.content:
            raw = entry.content[0].get("value", "")
        elif hasattr(entry, "summary") and entry.summary:
            raw = entry.summary
        elif hasattr(entry, "description") and entry.description:
            raw = entry.description
        else:
            raw = ""

        return strip_html(raw)

    @staticmethod
    def _extract_tags(entry: dict) -> list[str]:
        """Extract tags/categories from entry."""
        if hasattr(entry, "tags") and entry.tags:
            return [t.get("term", "") for t in entry.tags if t.get("term")]
        return []
