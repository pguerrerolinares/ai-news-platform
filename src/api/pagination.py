"""Filtering and pagination shared by the item listing endpoints."""

from __future__ import annotations

from datetime import date
from typing import Any

from fastapi import HTTPException
from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from src.api.schemas import NewsItemResponse
from src.core.models import NewsItem
from src.core.queries import day_end_exclusive, day_start, effective_date


def set_total_count_header(response: Response, count: int) -> None:
    """Set X-Total-Count header on a response."""
    response.headers["X-Total-Count"] = str(count)


def check_date_range(date_from: date | None, date_to: date | None) -> None:
    """Reject an inverted date range with an actionable 422 (never an empty list)."""
    if date_from is not None and date_to is not None and date_from > date_to:
        raise HTTPException(
            status_code=422,
            detail=f"date_from ({date_from}) must not be after date_to ({date_to})",
        )


def filter_items(
    query: Select[Any],
    *,
    topic: str | None = None,
    source: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
) -> Select[Any]:
    """Apply the common optional item filters (dates inclusive); empty values are ignored.

    An inverted date range raises a 422.
    """
    check_date_range(date_from, date_to)
    if topic:
        query = query.where(NewsItem.topic == topic)
    if source:
        query = query.where(NewsItem.source == source)
    if date_from:
        query = query.where(effective_date >= day_start(date_from))
    if date_to:
        query = query.where(effective_date < day_end_exclusive(date_to))
    return query


async def fetch_page(
    session: AsyncSession,
    response: Response,
    query: Select[Any],
    *order_by: Any,
    limit: int,
    offset: int,
) -> list[NewsItemResponse]:
    """Run one page of a NewsItem *query* and set X-Total-Count to its unpaginated total."""
    ids = query.with_only_columns(NewsItem.id).subquery()
    total = (await session.execute(select(func.count()).select_from(ids))).scalar_one()
    set_total_count_header(response, total)

    result = await session.execute(query.order_by(*order_by).offset(offset).limit(limit))
    return [NewsItemResponse.model_validate(item) for item in result.scalars().all()]
