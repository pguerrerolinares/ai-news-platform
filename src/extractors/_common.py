"""Helpers shared by the concrete extractors."""

from __future__ import annotations

from calendar import timegm
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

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
