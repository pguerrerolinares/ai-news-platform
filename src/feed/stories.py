"""Group ranked items into stories at read time (ADR-009).

Nothing is stored, merged or dropped: every item of a story is either its lead or part
of the lead's coverage.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import Select, and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from src.core.config import get_settings
from src.core.models import ItemEmbedding, NewsItem
from src.core.text_utils import title_similarity

# Calibrated on hand-labelled production pairs for "same story" only (ADR-009). Not a
# general relatedness cutoff: ADR-006 still applies to search and trends.
_WINDOW = timedelta(days=3)
_MAX_DISTANCE = 0.30
_CLOSE_DISTANCE = 0.275  # at or below this, titles need not look alike
_MIN_TITLE_SIMILARITY = 0.40


@dataclass(frozen=True)
class CoverageItem:
    """Compact view of a non-lead item of a story."""

    id: UUID
    title: str
    source: str
    topic: str | None
    url: str | None
    published_at: datetime | None
    created_at: datetime


@dataclass(frozen=True)
class Story:
    """A lead item plus its coverage; ``None`` means the lead has no embedding to compare."""

    lead: NewsItem
    coverage: list[CoverageItem] | None


def is_same_story(title: str, other_title: str, distance: float) -> bool:
    """Whether two items published within the window tell the same story."""
    if distance <= _CLOSE_DISTANCE:
        return True
    return (
        distance <= _MAX_DISTANCE and title_similarity(title, other_title) >= _MIN_TITLE_SIMILARITY
    )


async def fetch_stories(
    session: AsyncSession, ranked: Select[tuple[NewsItem]], *, limit: int, offset: int = 0
) -> list[Story]:
    """Return one page of stories from *ranked*, an ordered NewsItem query.

    ``limit`` and ``offset`` count stories, so it reads more items than it returns, and
    twice as many again whenever too many of them belong to the same stories.
    """
    needed = offset + limit
    size = 2 * needed
    while True:
        items = list((await session.execute(ranked.limit(size))).scalars().all())
        stories = group_stories(items, await _load_neighbours(session, items))
        if len(stories) >= needed or len(items) < size:
            return stories[offset:needed]
        size *= 2


def group_stories(
    items: Sequence[NewsItem], neighbours: dict[UUID, list[CoverageItem]]
) -> list[Story]:
    """Group *items* (best first) into stories; the best-ranked item of each one leads it.

    Items join a story by matching its lead, never another member, so a chain of loosely
    related items cannot grow into one story. An item missing from *neighbours* has no
    embedding and is returned on its own.
    """
    claimed: set[UUID] = set()
    stories: list[Story] = []
    for item in items:
        if item.id in claimed:
            continue
        near = neighbours.get(item.id)
        coverage = None if near is None else [n for n in near if n.id not in claimed]
        claimed.update([item.id], (n.id for n in coverage or ()))
        stories.append(Story(item, coverage))
    return stories


async def _load_neighbours(
    session: AsyncSession, items: Sequence[NewsItem]
) -> dict[UUID, list[CoverageItem]]:
    """Map each embedded item to the items telling the same story, best ranked first.

    Looks at the whole corpus, not just *items*, so coverage crosses topics and sources.
    A ``distance <= x`` filter never uses the HNSW index, so it cannot truncate (ADR-006).
    """
    model = get_settings().embedding_model
    ids = [item.id for item in items]
    embedded = await session.execute(
        select(ItemEmbedding.item_id).where(
            ItemEmbedding.item_id.in_(ids), ItemEmbedding.model == model
        )
    )
    neighbours: dict[UUID, list[CoverageItem]] = {item_id: [] for item_id in embedded.scalars()}

    lead, other = aliased(NewsItem), aliased(NewsItem)
    lead_emb, other_emb = aliased(ItemEmbedding), aliased(ItemEmbedding)
    lead_date = func.coalesce(lead.published_at, lead.created_at)
    other_date = func.coalesce(other.published_at, other.created_at)
    distance = lead_emb.embedding.cosine_distance(other_emb.embedding)
    rows = await session.execute(
        select(
            lead.id,
            lead.title,
            distance,
            other.id,
            other.title,
            other.source,
            other.topic,
            other.url,
            other.published_at,
            other.created_at,
        )
        .select_from(lead)
        .join(lead_emb, and_(lead_emb.item_id == lead.id, lead_emb.model == model))
        .join(
            other,
            and_(
                other.id != lead.id,
                other_date.between(lead_date - _WINDOW, lead_date + _WINDOW),
            ),
        )
        .join(other_emb, and_(other_emb.item_id == other.id, other_emb.model == model))
        .where(lead.id.in_(ids), distance <= _MAX_DISTANCE)
        .order_by(other.composite_score.desc().nulls_last(), other.id)
    )
    for lead_id, lead_title, dist, *fields in rows:
        candidate = CoverageItem(*fields)
        if is_same_story(lead_title, candidate.title, dist):
            neighbours[lead_id].append(candidate)
    return neighbours
