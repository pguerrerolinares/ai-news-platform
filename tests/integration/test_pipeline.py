"""Integration tests for the pipeline → DB interaction."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from src.core.models import DailyBriefing, ItemEmbedding, NewsItem
from src.pipeline.stages.store import (
    embed_new_items,
    embed_new_items_with_status,
    save_briefing,
    store_classified_items,
)
from src.rag.embeddings import EmbeddingService
from tests.factories import make_classified_item
from tests.integration.conftest import seed_news_item

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="session")]


class TestStoreClassifiedItems:
    """Tests for store_classified_items against real PostgreSQL."""

    async def test_stores_items_in_db(self, db_session):
        """Classified items are written as NewsItem rows."""
        items = [
            make_classified_item(
                title=f"Article {i}",
                url=f"https://example.com/store-{i}",
            )
            for i in range(5)
        ]

        count = await store_classified_items(db_session, items)

        assert count == 5
        result = await db_session.execute(select(func.count(NewsItem.id)))
        assert result.scalar_one() == 5

    async def test_dedup_by_content_hash(self, db_session):
        """Duplicate content_hash is silently skipped (ON CONFLICT DO NOTHING)."""
        item = make_classified_item(title="Same Title", url="https://example.com/same")
        await store_classified_items(db_session, [item])
        count2 = await store_classified_items(db_session, [item])

        assert count2 == 0
        result = await db_session.execute(select(func.count(NewsItem.id)))
        assert result.scalar_one() == 1

    async def test_batch_commit(self, db_session):
        """30 items (> BATCH_COMMIT_SIZE=25) are all stored across 2 batches."""
        items = [
            make_classified_item(
                title=f"Batch {i}",
                url=f"https://example.com/batch-{i}",
            )
            for i in range(30)
        ]

        count = await store_classified_items(db_session, items)

        assert count == 30
        result = await db_session.execute(select(func.count(NewsItem.id)))
        assert result.scalar_one() == 30

    async def test_stores_correct_fields(self, db_session):
        """All ClassifiedItem fields map correctly to NewsItem columns."""
        item = make_classified_item(
            title="Field Test",
            url="https://example.com/fields",
            topic="tools",
            relevance_score=0.88,
            priority=3,
            trending=True,
            summary="Test summary",
            dev_value_score=0.77,
        )

        await store_classified_items(db_session, [item])

        result = await db_session.execute(select(NewsItem))
        row = result.scalar_one()

        assert row.title == "Field Test"
        assert row.source == "hackernews"
        assert row.topic == "tools"
        assert row.relevance_score == pytest.approx(0.88)
        assert row.priority == 3
        assert row.trending is True
        assert row.summary == "Test summary"
        assert row.dev_value_score == pytest.approx(0.77)
        assert row.content_hash is not None
        assert row.url == "https://example.com/fields"


class TestSaveBriefing:
    """Tests for save_briefing against real PostgreSQL."""

    async def test_briefing_created(self, db_session):
        """A new DailyBriefing row is created with correct stats."""
        await save_briefing(
            db_session,
            items_extracted=20,
            items_after_dedup=15,
            items_stored=10,
            sources_used=["hackernews", "arxiv"],
            duration_seconds=3.5,
            trending_count=2,
        )

        # Savepoint isolation guarantees only our test's data exists
        result = await db_session.execute(select(DailyBriefing))
        briefing = result.scalar_one()

        assert briefing.items_extracted == 20
        assert briefing.items_after_dedup == 15
        assert briefing.total_items == 10
        assert briefing.trending_count == 2
        assert briefing.duration_seconds == pytest.approx(3.5)
        assert briefing.sources_used == {"sources": ["hackernews", "arxiv"]}

    async def test_briefing_accumulates(self, db_session):
        """Running twice in the same day accumulates stats, not replaces."""
        await save_briefing(
            db_session,
            items_extracted=10,
            items_after_dedup=8,
            items_stored=5,
            sources_used=["hackernews"],
            duration_seconds=2.0,
            trending_count=1,
        )
        await save_briefing(
            db_session,
            items_extracted=6,
            items_after_dedup=4,
            items_stored=3,
            sources_used=["arxiv"],
            duration_seconds=1.5,
            trending_count=0,
        )

        result = await db_session.execute(select(DailyBriefing))
        briefing = result.scalar_one()

        assert briefing.items_extracted == 6  # replaced by latest run
        assert briefing.total_items == 8  # 5 + 3 (accumulated)
        assert briefing.trending_count == 0  # replaced by latest run
        assert briefing.duration_seconds == pytest.approx(1.5)  # replaced by latest run

    async def test_empty_pipeline(self, db_session):
        """Briefing with 0 items stored is valid."""
        await save_briefing(
            db_session,
            items_extracted=0,
            items_after_dedup=0,
            items_stored=0,
            sources_used=[],
            duration_seconds=0.1,
        )

        result = await db_session.execute(select(DailyBriefing))
        briefing = result.scalar_one()
        assert briefing.total_items == 0

    async def test_two_same_day_calls_leave_a_single_row(self, db_session):
        """#4 acceptance criterion 1: two save_briefing calls for the same
        day must not raise and must leave exactly one row -- the bug this
        replaces was a SELECT-then-INSERT race that threw IntegrityError on
        the second call's INSERT."""
        await save_briefing(
            db_session,
            items_extracted=5,
            items_after_dedup=4,
            items_stored=2,
            sources_used=["hackernews"],
            duration_seconds=1.0,
        )
        await save_briefing(
            db_session,
            items_extracted=3,
            items_after_dedup=2,
            items_stored=1,
            sources_used=["arxiv"],
            duration_seconds=0.5,
        )

        result = await db_session.execute(select(func.count()).select_from(DailyBriefing))
        assert result.scalar_one() == 1

    async def test_sources_used_merges_across_runs(self, db_session):
        """sources_used is the union (deduped, sorted) of every run's
        sources for the day, not just the latest run's -- unlike
        items_extracted/duration_seconds/trending_count, which replace."""
        await save_briefing(
            db_session,
            items_extracted=5,
            items_after_dedup=4,
            items_stored=2,
            sources_used=["hackernews"],
            duration_seconds=1.0,
        )
        await save_briefing(
            db_session,
            items_extracted=3,
            items_after_dedup=2,
            items_stored=1,
            sources_used=["arxiv", "hackernews"],
            duration_seconds=0.5,
        )

        db_session.expire_all()  # avoid reading a stale identity-mapped row
        result = await db_session.execute(select(DailyBriefing))
        briefing = result.scalar_one()
        assert briefing.sources_used == {"sources": ["arxiv", "hackernews"]}

    async def test_concurrent_same_day_save_briefing_does_not_race(
        self,
        integration_engine: AsyncEngine,
    ) -> None:
        """#4: two runs finishing together must not IntegrityError on the INSERT.

        Uses two independent sessions (not the savepoint db_session): A writes
        today's row and holds its commit; B runs concurrently; then A commits.
        The old SELECT-then-INSERT raised UniqueViolation here.
        """
        today = datetime.now(tz=UTC).date()
        kwargs = {"items_extracted": 1, "items_after_dedup": 1, "duration_seconds": 1.0}
        try:
            async with (
                AsyncSession(integration_engine, expire_on_commit=False) as a,
                AsyncSession(integration_engine, expire_on_commit=False) as b,
            ):
                a_commit = a.commit
                gate = asyncio.Event()

                async def held_commit() -> None:
                    await gate.wait()
                    await a_commit()

                a.commit = held_commit  # type: ignore[method-assign]
                task_a = asyncio.create_task(
                    save_briefing(a, items_stored=5, sources_used=["hackernews"], **kwargs)
                )
                await asyncio.sleep(0.2)  # A has written its row, not committed
                task_b = asyncio.create_task(
                    save_briefing(b, items_stored=3, sources_used=["arxiv"], **kwargs)
                )
                await asyncio.sleep(0.2)  # B is blocked on A's uncommitted row
                gate.set()
                await asyncio.gather(task_a, task_b)

            async with AsyncSession(integration_engine) as s:
                briefing = (
                    await s.execute(select(DailyBriefing).where(DailyBriefing.date == today))
                ).scalar_one()
                assert briefing.total_items == 8
                assert briefing.sources_used == {"sources": ["arxiv", "hackernews"]}
        finally:
            async with AsyncSession(integration_engine) as s:
                await s.execute(delete(DailyBriefing).where(DailyBriefing.date == today))
                await s.commit()


class TestEmbedNewItems:
    """Test embed_new_items writes embeddings to item_embeddings table."""

    async def test_embeds_items_without_embeddings(self, db_session):
        """Items without embeddings get new rows in item_embeddings."""
        for i in range(3):
            await seed_news_item(
                db_session,
                title=f"Embed {i}",
                url=f"https://example.com/embed-{i}",
            )

        mock_embed = AsyncMock(spec=EmbeddingService)
        mock_embed.prepare_text = EmbeddingService.prepare_text
        mock_embed.embed_batch.return_value = [[0.5] * 512] * 3

        count = await embed_new_items(db_session, embed_service=mock_embed)

        assert count == 3
        result = await db_session.execute(select(func.count(ItemEmbedding.item_id)))
        assert result.scalar_one() == 3

    async def test_concurrent_runs_embed_each_item_once(
        self, integration_engine: AsyncEngine
    ) -> None:
        """#19: two tiers over the same pending items must not send the same texts twice."""
        titles = [f"Concurrent embed {i}" for i in range(20)]
        sent: list[str] = []

        async def embed_batch(texts: list[str]) -> list[list[float]]:
            sent.extend(texts)
            await asyncio.sleep(0.2)  # the other run selects meanwhile
            return [[0.5] * 512 for _ in texts]

        mock_embed = AsyncMock(spec=EmbeddingService)
        mock_embed.prepare_text = EmbeddingService.prepare_text
        mock_embed.embed_batch.side_effect = embed_batch

        async def run() -> tuple[int, bool]:
            async with AsyncSession(integration_engine, expire_on_commit=False) as s:
                return await embed_new_items_with_status(s, mock_embed)

        try:
            async with AsyncSession(integration_engine) as s:
                for title in titles:
                    await seed_news_item(s, title=title)
                await s.commit()

            results = await asyncio.gather(run(), run())

            # How the items are split between the runs depends on timing.
            assert sum(count for count, _ in results) == 20
            assert not any(failed for _, failed in results)
            assert sorted(sent) == sorted(titles)
        finally:
            async with AsyncSession(integration_engine) as s:
                await s.execute(delete(NewsItem).where(NewsItem.title.in_(titles)))
                await s.commit()

    async def test_does_not_wait_for_items_another_run_is_updating(
        self, integration_engine: AsyncEngine
    ) -> None:
        """#19: waiting on a row held by store_classified_items is half of a deadlock."""
        mock_embed = AsyncMock(spec=EmbeddingService)
        mock_embed.prepare_text = EmbeddingService.prepare_text
        mock_embed.embed_batch.side_effect = lambda texts: [[0.5] * 512 for _ in texts]
        ids = []
        try:
            async with AsyncSession(integration_engine, expire_on_commit=False) as s:
                held = await seed_news_item(s, title="Held")
                free = await seed_news_item(s, title="Free")
                ids = [held.id, free.id]
                await s.commit()

            async with (
                AsyncSession(integration_engine) as storing,
                AsyncSession(integration_engine, expire_on_commit=False) as embedding,
            ):
                await storing.execute(
                    update(NewsItem).where(NewsItem.id == held.id).values(content_hash="changed")
                )
                result = await asyncio.wait_for(
                    embed_new_items_with_status(embedding, mock_embed), timeout=5
                )

            assert result == (1, False)
            mock_embed.embed_batch.assert_awaited_once_with(["Free"])
        finally:
            async with AsyncSession(integration_engine) as s:
                await s.execute(delete(NewsItem).where(NewsItem.id.in_(ids)))
                await s.commit()
