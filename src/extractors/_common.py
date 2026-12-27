"""Helpers shared by the concrete extractors."""

from __future__ import annotations

import asyncio
from calendar import timegm
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import feedparser

from src.core.metrics import items_extracted_total

if TYPE_CHECKING:
    import structlog

    from src.extractors.base import ExtractedItem


def record_extraction(
    logger: structlog.stdlib.BoundLogger, source: str, items: list[ExtractedItem], **counts: int
) -> None:
    """Count the extracted items and log the end of a run under the caller's logger."""
    items_extracted_total.labels(source=source).inc(len(items))
    logger.info("extraction_complete", source=source, count=len(items), **counts)


def raise_if_all_failed(errors: list[Exception], total: int, what: str) -> None:
    """Raise when all of a run's ``total`` requests failed; a partial failure passes.

    run_extraction counts the exception once and feeds the circuit breaker.
    """
    if errors and len(errors) == total:
        raise RuntimeError(f"All {total} {what} failed: {errors[-1]!r}") from errors[-1]


async def parse_feed(body: str) -> feedparser.FeedParserDict:
    """Parse an RSS/Atom body, raising if it is not a feed.

    feedparser never raises: a maintenance page served with a 200 comes out as a
    feed with no entries, the same as a feed with nothing new.
    """
    feed = await asyncio.to_thread(feedparser.parse, body)
    if not feed.entries and not feed.get("version"):
        raise ValueError(f"Not an RSS/Atom feed: {body[:80]!r}")
    return feed


def parse_feed_date(entry: Any) -> datetime | None:
    """Return a feedparser entry's published date, falling back to its updated date."""
    for field in ("published_parsed", "updated_parsed"):
        parsed = getattr(entry, field, None)
        if parsed:
            try:
                return datetime.fromtimestamp(timegm(parsed), tz=UTC)
            except (ValueError, OverflowError, OSError):
                pass
    return None
