"""API routes for daily briefings."""

from datetime import date

from fastapi import APIRouter, Depends, Query, Request, Response
from slowapi import Limiter
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from src.api.auth import UserClaims, require_auth_or_guest
from src.api.caching import set_cache_header
from src.api.errors import APIError
from src.api.pagination import set_total_count_header
from src.api.ratelimit import get_client_ip
from src.api.schemas import BriefingResponse, ErrorWrapper, StoryResponse
from src.core.database import get_session
from src.core.models import DailyBriefing, NewsItem
from src.core.queries import day_end_exclusive, day_start, effective_date
from src.feed.stories import fetch_stories

router = APIRouter(prefix="/api/briefings", tags=["briefings"])
limiter = Limiter(key_func=get_client_ip)

# See src/api/routes/items.py for why metadata_ stays out of this set.
_DEFER_HEAVY_COLUMNS = (defer(NewsItem.full_text), defer(NewsItem.search_vector))


@router.get(
    "/{briefing_date}",
    response_model=BriefingResponse,
    responses={
        401: {"model": ErrorWrapper},
        404: {"model": ErrorWrapper},
    },
)
@limiter.limit("30/minute")
async def get_briefing(
    request: Request,
    response: Response,
    briefing_date: date,
    limit: int = Query(100, ge=1, le=500, description="Max stories to return"),
    offset: int = Query(0, ge=0, le=10_000, description="Stories to skip"),
    session: AsyncSession = Depends(get_session),
    _user: UserClaims = Depends(require_auth_or_guest),
) -> BriefingResponse:
    """Get the daily briefing for a specific date, its items grouped into stories (ADR-009).

    ``limit`` and ``offset`` count stories; X-Total-Count counts the items of the date.
    """
    result = await session.execute(select(DailyBriefing).where(DailyBriefing.date == briefing_date))
    briefing = result.scalar_one_or_none()

    # Use timestamp range for index-friendly queries
    date_filter = (effective_date >= day_start(briefing_date)) & (
        effective_date < day_end_exclusive(briefing_date)
    )

    # Count total items for this date
    items_count = (
        await session.execute(select(func.count(NewsItem.id)).where(date_filter))
    ).scalar_one()

    # If no briefing AND no items, truly nothing exists for this date
    if not briefing and items_count == 0:
        raise APIError(404, "BRIEFING_NOT_FOUND", f"No data found for {briefing_date}")

    set_total_count_header(response, items_count)

    stories = await fetch_stories(
        session,
        select(NewsItem)
        .options(*_DEFER_HEAVY_COLUMNS)
        .where(date_filter)
        .order_by(NewsItem.score.desc().nulls_last(), NewsItem.id),
        limit=limit,
        offset=offset,
    )
    items = [StoryResponse.from_story(story) for story in stories]

    set_cache_header(response)
    if briefing:
        return BriefingResponse.model_validate(briefing).model_copy(update={"items": items})
    # Synthesize minimal response from items only (no DailyBriefing record exists)
    return BriefingResponse(date=briefing_date, items=items)


@router.get(
    "",
    response_model=list[BriefingResponse],
    responses={401: {"model": ErrorWrapper}},
)
@limiter.limit("30/minute")
async def list_briefings(
    request: Request,
    response: Response,
    limit: int = Query(30, ge=1, le=90, description="Max briefings to return"),
    offset: int = Query(0, ge=0, description="Offset for pagination"),
    session: AsyncSession = Depends(get_session),
    _user: UserClaims = Depends(require_auth_or_guest),
) -> list[BriefingResponse]:
    """List recent daily briefings (without items)."""
    total = (await session.execute(select(func.count(DailyBriefing.date)))).scalar_one()
    set_total_count_header(response, total)

    result = await session.execute(
        select(DailyBriefing).order_by(DailyBriefing.date.desc()).offset(offset).limit(limit)
    )
    set_cache_header(response)
    # DailyBriefing has no `items` attribute, so each response keeps the empty default.
    return [BriefingResponse.model_validate(b) for b in result.scalars().all()]
