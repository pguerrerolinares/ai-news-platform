"""GitHub Trending extractor via GitHub Search API."""

from __future__ import annotations

import asyncio
import html
from datetime import UTC, datetime, timedelta

import httpx

from src.core.config import get_settings
from src.core.dates import parse_iso_z
from src.core.logging import get_logger
from src.core.metrics import extractor_duration_seconds
from src.extractors._common import record_extraction
from src.extractors.base import BaseExtractor, ExtractedItem

logger = get_logger(__name__)
SEARCH_URL = "https://api.github.com/search/repositories"

# Cap on how long _check_rate_limit will actually sleep. GitHub's rate-limit
# reset window can be up to ~1h away; blocking the whole extractor (and the
# scheduler tier running it, see src.pipeline.scheduler) for that long is
# worse than returning early with whatever was already extracted.
_RATE_LIMIT_SLEEP_CAP_SECONDS = 60


class GitHubExtractor(BaseExtractor):
    """Extracts trending AI repositories from GitHub Search API."""

    @property
    def source_name(self) -> str:
        return "github_search"

    async def extract(self, since_hours: int = 48) -> list[ExtractedItem]:
        settings = get_settings()
        queries = settings.github_search_queries_list
        min_stars = settings.github_min_stars
        max_items = settings.max_items_per_source
        token = settings.github_token

        since_date = (datetime.now(tz=UTC) - timedelta(hours=since_hours)).strftime("%Y-%m-%d")
        seen_urls: set[str] = set()
        items: list[ExtractedItem] = []
        errors: list[Exception] = []

        headers: dict[str, str] = {
            "Accept": "application/vnd.github.v3+json",
            "User-Agent": "AI-News-Platform/1.0",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"

        with extractor_duration_seconds.labels(source=self.source_name).time():
            async with httpx.AsyncClient(timeout=30, headers=headers) as client:
                for query in queries:
                    try:
                        new_items, resp = await self._search(
                            client, query, since_date, min_stars, seen_urls
                        )
                        items.extend(new_items)
                        if await self._check_rate_limit(resp):
                            break
                    except Exception as exc:
                        errors.append(exc)
                        logger.warning(
                            "github_search_failed",
                            query=query,
                            error=str(exc),
                        )

        # Raise on total failure so run_extraction counts it and feeds the circuit
        # breaker. A query that succeeds with no results is a legitimate empty run.
        if errors and len(errors) == len(queries):
            raise RuntimeError(
                f"All {len(queries)} GitHub searches failed: {errors[-1]!r}"
            ) from errors[-1]

        items.sort(key=lambda x: x.score or 0, reverse=True)
        items = items[:max_items]

        record_extraction(logger, self.source_name, items, queries=len(queries))

        return items

    async def _search(
        self,
        client: httpx.AsyncClient,
        query: str,
        since_date: str,
        min_stars: int,
        seen_urls: set[str],
    ) -> tuple[list[ExtractedItem], httpx.Response]:
        q = f"{query} stars:>{min_stars} pushed:>={since_date}"
        params = {"q": q, "sort": "updated", "order": "desc", "per_page": 30}
        max_age_days = get_settings().github_max_repo_age_days

        resp = await client.get(SEARCH_URL, params=params)
        resp.raise_for_status()
        data = resp.json()

        items: list[ExtractedItem] = []
        for repo in data.get("items", []):
            url = repo.get("html_url", "")
            if url in seen_urls:
                continue
            seen_urls.add(url)

            name = html.unescape(repo.get("name", ""))
            description = html.unescape(repo.get("description") or "")
            title = f"{name}: {description}" if description else name

            pushed = parse_iso_z(repo.get("pushed_at", ""))
            created_at_dt = parse_iso_z(repo.get("created_at", ""))

            # Repo age filter: skip repos older than configured threshold
            if (
                created_at_dt is not None
                and max_age_days > 0
                and (datetime.now(tz=UTC) - created_at_dt).days > max_age_days
            ):
                continue

            items.append(
                ExtractedItem(
                    title=title,
                    source=self.source_name,
                    url=url,
                    text=description,
                    author=repo.get("owner", {}).get("login", "unknown"),
                    published_at=pushed,
                    score=repo.get("stargazers_count", 0),
                    source_created_at=created_at_dt,
                    metadata={
                        "language": repo.get("language"),
                        "stars": repo.get("stargazers_count", 0),
                        "forks": repo.get("forks_count", 0),
                        "topics": repo.get("topics", []),
                        "full_name": repo.get("full_name", ""),
                        "created_at": repo.get("created_at"),
                        "search_query": query,
                    },
                )
            )

        return items, resp

    async def _check_rate_limit(self, resp: httpx.Response) -> bool:
        """Sleep if GitHub rate limit is nearly exhausted.

        Returns True if the caller should stop issuing further requests this
        batch: when the reset is farther away than
        ``_RATE_LIMIT_SLEEP_CAP_SECONDS``, sleeping would block the whole
        extractor (and its scheduler tier) for up to ~1h, so instead this
        logs a warning and signals the caller to stop early and keep
        whatever was already extracted.
        """
        remaining = resp.headers.get("X-RateLimit-Remaining")
        if remaining is None:
            return False
        try:
            if int(remaining) <= 1:
                reset_ts = int(resp.headers.get("X-RateLimit-Reset", "0"))
                now_ts = int(datetime.now(tz=UTC).timestamp())
                sleep_for = max(0, reset_ts - now_ts) + 1
                if sleep_for <= _RATE_LIMIT_SLEEP_CAP_SECONDS:
                    logger.info(
                        "github_rate_limit_near",
                        remaining=remaining,
                        sleep_seconds=sleep_for,
                    )
                    await asyncio.sleep(sleep_for)
                    return False
                logger.warning(
                    "github_rate_limit_exceeded_cap",
                    remaining=remaining,
                    reset_ts=reset_ts,
                    sleep_seconds=sleep_for,
                )
                return True
        except (ValueError, TypeError):
            pass
        return False
