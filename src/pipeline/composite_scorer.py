"""Composite scoring for news item ranking."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from urllib.parse import urlparse

from src.classifiers.base import ClassifiedItem
from src.core.config import get_settings
from src.core.logging import get_logger

log = get_logger(__name__)

TOPIC_WEIGHTS: dict[str, float] = {
    "models": 1.0,
    "products": 1.0,
    "regulation": 1.0,
    "agents": 0.95,
    "tools": 0.85,
    "open_source": 0.85,
    "papers": 0.70,
}

DEFAULT_TOPIC_WEIGHT = 0.5

# Sources that have no engagement data
_NO_VELOCITY_SOURCES = frozenset({"arxiv", "rss"})

# Listed in HN_AUTHORITATIVE_DOMAINS, but anyone can publish on these and on their
# subdomains, so the domain does not vouch for a story.
_OPEN_PUBLISHING_DOMAINS = ("huggingface.co", "community.openai.com", "chat.openai.com")

# Minimum age floor to avoid division by zero
_MIN_AGE_HOURS = 1.0
_MIN_AGE_DAYS = _MIN_AGE_HOURS / 24.0


# A page older than this when it was submitted to Hacker News is not news. In a 30-day sample
# launches arrived up to 9 days late, and the next pages were 16 days old or more (ADR-011).
_OLD_PAGE_AGE = timedelta(days=14)


def _news_date(published_at: datetime | None, metadata: dict | None) -> datetime | None:
    """Date that counts for recency: the linked page's if it was already old when submitted."""
    page_date = (metadata or {}).get("page_published_at")
    if published_at is None or page_date is None:
        return published_at
    page_published_at = datetime.fromisoformat(page_date)
    is_old = published_at - page_published_at > _OLD_PAGE_AGE
    return page_published_at if is_old else published_at


def _is_on(host: str, domains: Iterable[str]) -> bool:
    """True if host is one of the domains or a subdomain of one."""
    return any(f".{host}".endswith(f".{domain}") for domain in domains)


def compute_velocity(
    source: str,
    score: int | None,
    source_created_at: datetime | None = None,
    published_at: datetime | None = None,
    metadata: dict | None = None,
    now: datetime | None = None,
) -> float | None:
    """Compute engagement velocity for a source.

    Returns None for sources without engagement data (arxiv, rss).
    """
    metadata = metadata or {}

    if source in _NO_VELOCITY_SOURCES:
        return None

    if score is None or score <= 0:
        return 0.0

    if now is None:
        now = datetime.now(UTC)

    if source in ("github", "github_search"):
        # Trending already reports stars per day. Its items are dated at capture, so
        # total stars / age would give every repo the maximum velocity.
        if (stars_today := metadata.get("stars_today")) is not None:
            return float(stars_today)
        # GitHub: stars / days since repo creation
        ref_date = source_created_at or published_at
        if ref_date is None:
            return 0.0
        age_days = max(_MIN_AGE_DAYS, (now - ref_date).total_seconds() / 86400)
        return score / age_days

    if source == "huggingface" and metadata.get("type") != "daily_paper":
        # HF models: downloads field is already 24h velocity
        return float(score)

    # HN, Reddit, HF papers: score / hours since publication
    if published_at is None:
        return 0.0
    age_hours = max(_MIN_AGE_HOURS, (now - published_at).total_seconds() / 3600)
    return score / age_hours


class CompositeScorer:
    """Computes composite ranking score from velocity, relevance, recency, topic."""

    def __init__(self) -> None:
        settings = get_settings()
        self._w_vel = settings.composite_w_velocity
        self._w_rel = settings.composite_w_relevance
        self._w_rec = settings.composite_w_recency
        self._w_top = settings.composite_w_topic
        self._nv_w_rel = settings.composite_no_velocity_w_relevance
        self._nv_w_rec = settings.composite_no_velocity_w_recency
        self._nv_w_top = settings.composite_no_velocity_w_topic
        self._recency_window = settings.composite_recency_window_hours
        self._official_domains = settings.hn_authoritative_domains_list
        self._velocity_thresholds = {
            "github": settings.velocity_threshold_github,
            "github_search": settings.velocity_threshold_github,
            "hackernews": settings.velocity_threshold_hackernews,
            "reddit": settings.velocity_threshold_reddit,
            "huggingface": settings.velocity_threshold_huggingface,
            "huggingface_paper": settings.velocity_threshold_huggingface_paper,
        }

    def _normalize_velocity(
        self, velocity: float, source: str, metadata: dict | None = None
    ) -> float:
        metadata = metadata or {}
        key = source
        if source == "huggingface" and metadata.get("type") == "daily_paper":
            key = "huggingface_paper"
        threshold = self._velocity_thresholds.get(key, 500.0)
        return min(1.0, velocity / threshold)

    def _normalize_relevance(self, relevance: float) -> float:
        return max(0.0, min(1.0, (relevance - 0.75) / 0.25))

    def _compute_recency(self, published_at: datetime | None, now: datetime) -> float:
        if published_at is None:
            return 0.0
        age_hours = (now - published_at).total_seconds() / 3600
        return max(0.0, 1.0 - (age_hours / self._recency_window))

    def _is_official_story(self, source: str, url: str) -> bool:
        """True for a Hacker News story linking to an official domain, whatever its lane."""
        # Browsers read "\\" as "/", urlparse does not: they would disagree on the host.
        if source != "hackernews" or "\\" in url:
            return False
        try:
            host = (urlparse(url).hostname or "").rstrip(".")
        except ValueError:  # malformed URL: it names no domain
            return False
        return _is_on(host, self._official_domains) and not _is_on(host, _OPEN_PUBLISHING_DOMAINS)

    def _composite(
        self,
        *,
        source: str,
        url: str,
        score: int | None,
        topic: str,
        relevance: float,
        published_at: datetime | None,
        source_created_at: datetime | None,
        metadata: dict | None,
        now: datetime | None,
        captured_at: datetime | None = None,
    ) -> float:
        if now is None:
            now = datetime.now(UTC)

        relevance_norm = self._normalize_relevance(relevance)
        recency = self._compute_recency(_news_date(published_at, metadata), now)
        topic_weight = TOPIC_WEIGHTS.get(topic, DEFAULT_TOPIC_WEIGHT)
        velocity = compute_velocity(
            source, score, source_created_at, published_at, metadata, captured_at or now
        )

        without_velocity = (
            self._nv_w_rel * relevance_norm
            + self._nv_w_rec * recency
            + self._nv_w_top * topic_weight
        )
        if velocity is None:
            return without_velocity

        with_velocity = (
            self._w_vel * self._normalize_velocity(velocity, source, metadata)
            + self._w_rel * relevance_norm
            + self._w_rec * recency
            + self._w_top * topic_weight
        )
        if self._is_official_story(source, url):
            # The domain vouches for it: points can raise the score, never sink it.
            return max(with_velocity, without_velocity)
        return with_velocity

    def score(self, item: ClassifiedItem, now: datetime | None = None) -> float:
        """Compute composite score for a single classified item."""
        ei = item.item  # ExtractedItem
        return self._composite(
            source=ei.source,
            url=ei.url,
            score=ei.score,
            topic=item.topic,
            relevance=item.relevance_score,
            published_at=ei.published_at,
            source_created_at=ei.source_created_at,
            metadata=ei.metadata,
            now=now,
        )

    def score_newsitem(self, item: object, now: datetime | None = None) -> float:
        """Rescore a persisted NewsItem: recency as of ``now``, velocity as of capture.

        The engagement score is stored once, at ingestion, so dividing it by the age at read
        time would sink every item within hours. With ``now=item.created_at`` this returns
        what the pipeline computed, unless a later upsert raised the stored score.
        """
        return self._composite(
            source=getattr(item, "source", ""),
            url=getattr(item, "url", None) or "",
            score=getattr(item, "score", None),
            topic=getattr(item, "topic", None) or "",
            relevance=getattr(item, "relevance_score", None) or 0.0,
            published_at=getattr(item, "published_at", None),
            source_created_at=getattr(item, "source_created_at", None),
            metadata=getattr(item, "metadata_", None),
            now=now,
            captured_at=getattr(item, "created_at", None),
        )

    def score_batch(self, items: list[ClassifiedItem]) -> list[ClassifiedItem]:
        """Compute composite scores for a batch, setting composite_score on each."""
        now = datetime.now(UTC)
        for item in items:
            item.composite_score = self.score(item, now=now)
        log.info("composite_scoring_complete", count=len(items))
        return items
