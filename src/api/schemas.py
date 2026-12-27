"""Pydantic schemas for API request/response models."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

from src.feed.stories import Story


class NewsItemResponse(BaseModel):
    id: uuid.UUID
    title: str
    summary: str | None = None
    url: str | None = None
    source: str
    topic: str | None = None
    relevance_score: float | None = None
    dev_value_score: float | None = None
    credibility_score: float | None = None
    priority: int | None = None
    trending: bool = False
    published_at: datetime | None = None
    created_at: datetime
    author: str | None = None
    score: int | None = None
    composite_score: float | None = None

    model_config = {"from_attributes": True}


class CoverageItemResponse(BaseModel):
    id: uuid.UUID
    title: str
    source: str
    topic: str | None = None
    url: str | None = None
    published_at: datetime | None = None
    created_at: datetime

    model_config = {"from_attributes": True}


class StoryResponse(NewsItemResponse):
    """An item leading a story, plus the other items about the same story."""

    coverage: list[CoverageItemResponse] | None = Field(
        None,
        description="Other items about the same story. Empty: none found. Null: not computed, "
        "the item has no embedding yet and may repeat another story.",
    )

    @classmethod
    def from_story(cls, story: Story) -> StoryResponse:
        coverage = story.coverage
        return cls(
            **NewsItemResponse.model_validate(story.lead).model_dump(),
            coverage=None
            if coverage is None
            else [CoverageItemResponse.model_validate(item) for item in coverage],
        )


EngagementKind = Literal["points", "stars", "downloads", "upvotes"]


class EngagementResponse(BaseModel):
    kind: EngagementKind
    value: int


class NewsItemDetailResponse(NewsItemResponse):
    full_text: str | None = None
    discussion_url: str | None = None
    engagement: EngagementResponse | None = None


class BriefingResponse(BaseModel):
    date: date
    total_items: int | None = None
    items_extracted: int | None = None
    items_after_dedup: int | None = None
    items_filtered: int | None = None
    trending_count: int | None = None
    duration_seconds: float | None = None
    sources_used: dict[str, list[str]] | None = None
    generated_at: datetime | None = None
    items: list[StoryResponse] = []

    model_config = {"from_attributes": True}


class CountResponse(BaseModel):
    count: int


class StatsSummaryResponse(BaseModel):
    total_items: int
    items_today: int
    sources_count: int
    topics_count: int
    trending_today: int


class StatsGroupResponse(BaseModel):
    name: str
    count: int


class StatsDateResponse(BaseModel):
    date: date
    count: int


class ErrorResponse(BaseModel):
    code: str
    message: str


class ErrorWrapper(BaseModel):
    error: ErrorResponse


class GuestTokenResponse(BaseModel):
    access_token: str
    expires_in: int
    token_type: str = "bearer"


class ChatRequest(BaseModel):
    question: str = Field(..., min_length=3, max_length=500)
    topic: str | None = Field(None, description="Filter context by topic")
    limit: int = Field(5, ge=1, le=20, description="Number of context items")


class SourceInfo(BaseModel):
    name: str
    count: int


class SourcesResponse(BaseModel):
    sources: list[SourceInfo]


class StatsGroupDateResponse(BaseModel):
    date: date
    group: str
    count: int


class ScoreDistributionResponse(BaseModel):
    range: str
    min_score: int
    max_score: int
    count: int


class TrendBucket(BaseModel):
    bucket: date
    count: int
    total_in_bucket: int
    share: float
    by_source: dict[str, int]
    by_distance: dict[str, int] | None = None


class TrendResponse(BaseModel):
    query: str
    method: Literal["keyword", "semantic"]
    granularity: Literal["week", "month"]
    since: date
    max_distance: float | None = None
    distance_edges: list[float] | None = None
    buckets: list[TrendBucket]
