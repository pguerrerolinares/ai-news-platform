"""Tests for src.pipeline.pipeline -- pipeline orchestration."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.classifiers.base import ClassifiedItem
from src.core.metrics import pipeline_duration_seconds, pipeline_runs_total
from src.extractors.arxiv import ArxivExtractor
from src.extractors.base import ExtractedItem
from src.extractors.hackernews import HackerNewsExtractor
from src.extractors.reddit import RedditExtractor
from src.extractors.rss import RSSExtractor
from src.pipeline.pipeline import run_pipeline
from src.pipeline.stages.extract import get_extractors, run_extraction
from src.pipeline.stages.store import save_briefing, store_classified_items


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _mock_settings(**overrides):
    """Return a Settings instance suitable for pipeline tests."""
    from src.core.config import Settings

    defaults = {
        "enabled_sources": "hackernews",
    }
    defaults.update(overrides)
    return Settings(**defaults)


def _make_extracted_item(
    title="Test Story",
    source="hackernews",
    url="https://example.com",
    score=100,
):
    """Create an ExtractedItem for testing."""
    return ExtractedItem(title=title, source=source, url=url, score=score)


def _make_classified_item(
    title="Test Story",
    source="hackernews",
    url="https://example.com",
    score=100,
    topic="models",
    relevance_score=0.9,
    credibility_score=0.8,
    summary="Test summary",
    priority=2,
    trending=False,
    dev_value_score=0.7,
):
    """Create a ClassifiedItem for testing."""
    item = _make_extracted_item(title=title, source=source, url=url, score=score)
    return ClassifiedItem(
        item=item,
        topic=topic,
        relevance_score=relevance_score,
        credibility_score=credibility_score,
        summary=summary,
        priority=priority,
        trending=trending,
        dev_value_score=dev_value_score,
    )


@contextmanager
def _patched_pipeline(
    settings, items, classified=(), *, validated=None, classify_error=None, validate_error=None
):
    """Patch every run_pipeline stage up to storage with canned results."""
    classified = list(classified)
    validate = AsyncMock(
        return_value=classified if validated is None else validated, side_effect=validate_error
    )
    classify = AsyncMock(return_value=classified, side_effect=classify_error)
    with (
        patch("src.pipeline.pipeline.get_settings", return_value=settings),
        patch("src.pipeline.pipeline.run_extraction", AsyncMock(return_value=items)),
        patch("src.pipeline.pipeline.deduplicate_items", return_value=items),
        patch("src.pipeline.pipeline.fetch_article_texts", AsyncMock()) as fetch_articles,
        patch("src.pipeline.pipeline.run_classification", classify),
        patch("src.pipeline.pipeline.run_scoring", return_value=classified),
        patch("src.pipeline.pipeline.CredibilityValidator") as validator_cls,
    ):
        validator_cls.return_value.validate = validate
        yield SimpleNamespace(classify=classify, validate=validate, fetch_articles=fetch_articles)


def _mock_session():
    """Create a mock AsyncSession."""
    session = AsyncMock()
    # Make execute return a result with rowcount=1 (successful insert)
    mock_result = MagicMock()
    mock_result.rowcount = 1
    session.execute.return_value = mock_result
    # For save_briefing: select query returns no existing briefing
    mock_select_result = MagicMock()
    mock_select_result.scalar_one_or_none.return_value = None
    # Default: first call is store_classified_items (insert), second is save_briefing (select)
    # We need to handle both cases, so let execute return the right thing based on context
    session.execute = AsyncMock(return_value=mock_result)
    session.commit = AsyncMock()
    session.add = MagicMock()
    return session


# ---------------------------------------------------------------------------
# get_extractors tests
# ---------------------------------------------------------------------------
class TestGetExtractors:
    """Verify get_extractors returns the right extractors for enabled sources."""

    def test_returns_empty_list_when_no_sources_enabled(self):
        """When ENABLED_SOURCES is empty, no extractors should be returned."""
        settings = _mock_settings(enabled_sources="")
        with patch("src.pipeline.stages.extract.get_settings", return_value=settings):
            extractors = get_extractors()

        assert extractors == []

    def test_returns_correct_extractor_types(self):
        """Each enabled source should produce the correct extractor class."""
        settings = _mock_settings(enabled_sources="hackernews,arxiv,reddit,rss")
        with patch("src.pipeline.stages.extract.get_settings", return_value=settings):
            extractors = get_extractors()

        type_map = {e.source_name: type(e) for e in extractors}
        assert type_map["hackernews"] is HackerNewsExtractor
        assert type_map["arxiv"] is ArxivExtractor
        assert type_map["reddit"] is RedditExtractor
        assert type_map["rss"] is RSSExtractor

    def test_unknown_source_raises_key_error(self):
        """Unknown source names raise KeyError (fail-fast on misconfiguration)."""
        settings = _mock_settings(enabled_sources="hackernews,unknown_source")
        with (
            patch("src.pipeline.stages.extract.get_settings", return_value=settings),
            pytest.raises(KeyError, match="unknown_source"),
        ):
            get_extractors()

    def test_preserves_order_hackernews_arxiv_reddit_rss(self):
        """Extractors should be returned in the order: hackernews, arxiv, reddit, rss."""
        settings = _mock_settings(enabled_sources="hackernews,arxiv,reddit,rss")
        with patch("src.pipeline.stages.extract.get_settings", return_value=settings):
            extractors = get_extractors()

        source_names = [e.source_name for e in extractors]
        assert source_names == ["hackernews", "arxiv", "reddit", "rss"]


# ---------------------------------------------------------------------------
# store_classified_items tests
# ---------------------------------------------------------------------------
class TestStoreClassifiedItems:
    """Verify store_classified_items maps ClassifiedItem fields to DB columns."""

    @pytest.mark.asyncio
    async def test_stores_empty_list_returns_zero(self):
        """Empty input should return 0 without calling session."""
        session = _mock_session()

        count = await store_classified_items(session, [])

        assert count == 0
        session.execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_stores_multiple_items(self):
        """Multiple items should all be inserted."""
        session = _mock_session()
        items = [
            _make_classified_item(title=f"Story {i}", url=f"https://s{i}.com") for i in range(3)
        ]

        count = await store_classified_items(session, items)

        assert count == 3
        assert session.execute.call_count == 3

    @pytest.mark.asyncio
    async def test_counts_only_new_inserts(self):
        """When on_conflict_do_nothing triggers, rowcount=0 items should not be counted."""
        session = _mock_session()
        # First insert succeeds (rowcount=1), second is a conflict (rowcount=0)
        result_new = MagicMock()
        result_new.rowcount = 1
        result_conflict = MagicMock()
        result_conflict.rowcount = 0
        session.execute = AsyncMock(side_effect=[result_new, result_conflict])

        items = [
            _make_classified_item(title="New Story", url="https://new.com"),
            _make_classified_item(title="Duplicate Story", url="https://dup.com"),
        ]

        count = await store_classified_items(session, items)

        assert count == 1


# ---------------------------------------------------------------------------
# save_briefing tests
# ---------------------------------------------------------------------------
class TestSaveBriefing:
    """Verify save_briefing issues a single atomic upsert.

    #4: this used to be a SELECT-then-branch (session.execute returning
    scalar_one_or_none, then either mutate the existing ORM object or
    session.add a new one) -- exactly the race that let two same-day runs
    hit an IntegrityError. It's now one INSERT ... ON CONFLICT DO UPDATE
    (see save_briefing's docstring), so there's no existing/new branch to
    unit-test with a mocked SELECT result anymore. The accumulate/replace/
    merge *semantics* (total_items accumulates, per-run stats replace,
    sources_used unions) depend on real Postgres evaluating the SET clause
    under a row lock, and are covered by
    tests/integration/test_pipeline.py::TestSaveBriefing instead.
    """

    @pytest.mark.asyncio
    async def test_issues_single_upsert_statement_and_commits(self):
        """No SELECT-then-insert: exactly one execute() call, then commit()."""
        session = _mock_session()

        await save_briefing(
            session,
            items_extracted=10,
            items_after_dedup=8,
            items_stored=5,
            sources_used=["hackernews"],
            duration_seconds=30.0,
            trending_count=3,
        )

        session.execute.assert_called_once()
        session.commit.assert_called_once()

    @pytest.mark.asyncio
    async def test_upsert_targets_date_conflict(self):
        """The statement is an INSERT with ON CONFLICT (date) DO UPDATE."""
        from sqlalchemy.dialects.postgresql.dml import Insert, OnConflictDoUpdate

        session = _mock_session()

        await save_briefing(
            session,
            items_extracted=10,
            items_after_dedup=8,
            items_stored=5,
            sources_used=["hackernews"],
            duration_seconds=30.0,
        )

        stmt = session.execute.call_args[0][0]
        assert isinstance(stmt, Insert)
        assert isinstance(stmt._post_values_clause, OnConflictDoUpdate)
        assert list(stmt._post_values_clause.inferred_target_elements) == ["date"]

    @pytest.mark.asyncio
    async def test_trending_count_defaults_to_zero(self):
        """When trending_count is not passed, it defaults to 0 in the insert values."""
        session = _mock_session()

        await save_briefing(
            session,
            items_extracted=10,
            items_after_dedup=8,
            items_stored=5,
            sources_used=["hackernews"],
            duration_seconds=30.0,
        )

        stmt = session.execute.call_args[0][0]
        assert stmt.compile().params["trending_count"] == 0


# ---------------------------------------------------------------------------
# run_pipeline tests
# ---------------------------------------------------------------------------
class TestRunPipeline:
    """Verify the full pipeline flow with classification, validation, and notification."""

    @pytest.fixture
    def _extracted_items(self):
        """Sample extracted items for pipeline tests."""
        return [
            ExtractedItem(
                title="New LLM model released",
                source="hackernews",
                url="https://example.com/llm",
                score=200,
                text="A new LLM model has been released with improved benchmarks.",
            ),
            ExtractedItem(
                title="AI agent framework update",
                source="arxiv",
                url="https://arxiv.org/paper1",
                score=50,
                text="Research paper on agentic AI systems.",
            ),
        ]

    @pytest.fixture
    def _classified_items(self, _extracted_items):
        """Sample classified items for pipeline tests."""
        return [
            ClassifiedItem(
                item=_extracted_items[0],
                topic="models",
                relevance_score=0.9,
                summary="New LLM model",
                priority=2,
                trending=True,
            ),
            ClassifiedItem(
                item=_extracted_items[1],
                topic="agents",
                relevance_score=0.85,
                summary="Agent framework",
                priority=3,
            ),
        ]

    @pytest.mark.asyncio
    async def test_pipeline_classifies_the_deduplicated_items(
        self,
        _extracted_items,
        _classified_items,
    ):
        """run_classification receives exactly what survived dedup."""
        settings = _mock_settings(
            enabled_sources="hackernews",
            anthropic_api_key="",
            enable_news_validation=False,
        )
        session = _mock_session()

        with _patched_pipeline(settings, _extracted_items, _classified_items) as stages:
            result = await run_pipeline(session)

        assert result is True
        stages.classify.assert_called_once_with(_extracted_items)

    async def test_articles_are_fetched_before_classifying(self, _extracted_items):
        settings = _mock_settings(enabled_sources="hackernews", anthropic_api_key="")

        async def _fetch(items):
            for item in items:
                item.article_text = "article"

        with _patched_pipeline(settings, _extracted_items) as stages:
            stages.fetch_articles.side_effect = _fetch
            stages.classify.side_effect = lambda items: (
                [] if all(i.article_text == "article" for i in items) else pytest.fail("no text")
            )
            assert await run_pipeline(_mock_session()) is True
        stages.classify.assert_called_once()

    @pytest.mark.asyncio
    async def test_pipeline_calls_validate(
        self,
        _extracted_items,
        _classified_items,
    ):
        """Pipeline should call CredibilityValidator.validate."""
        settings = _mock_settings(
            enabled_sources="hackernews",
            anthropic_api_key="",
            enable_news_validation=True,
        )
        session = _mock_session()

        with _patched_pipeline(settings, _extracted_items, _classified_items) as stages:
            result = await run_pipeline(session)

        assert result is True
        stages.validate.assert_called_once_with(_classified_items)

    @pytest.mark.asyncio
    async def test_pipeline_returns_false_on_no_items(self):
        """Pipeline should return False when no items are extracted."""
        settings = _mock_settings(
            enabled_sources="hackernews",
            anthropic_api_key="",
        )
        session = _mock_session()

        with (
            patch("src.pipeline.pipeline.get_settings", return_value=settings),
            patch(
                "src.pipeline.pipeline.run_extraction",
                new_callable=AsyncMock,
                return_value=[],
            ),
        ):
            result = await run_pipeline(session)

        assert result is False

    @pytest.mark.asyncio
    async def test_pipeline_computes_trending_count(self, _extracted_items):
        """Pipeline should compute trending_count from validated items."""
        settings = _mock_settings(
            enabled_sources="hackernews",
            anthropic_api_key="",
            enable_news_validation=False,
        )
        session = _mock_session()

        # Create items where 1 out of 2 is trending
        classified_items = [
            ClassifiedItem(
                item=_extracted_items[0],
                topic="models",
                relevance_score=0.9,
                priority=1,
                trending=True,
            ),
            ClassifiedItem(
                item=_extracted_items[1],
                topic="agents",
                relevance_score=0.85,
                priority=3,
                trending=False,
            ),
        ]

        with (
            _patched_pipeline(settings, _extracted_items, classified_items),
            patch("src.pipeline.pipeline.save_briefing", new_callable=AsyncMock) as mock_save,
        ):
            result = await run_pipeline(session)

        assert result is True
        # Check trending_count was passed to save_briefing
        call_kwargs = mock_save.call_args[1]
        assert call_kwargs["trending_count"] == 1  # only first item is trending


# ---------------------------------------------------------------------------
# run_extraction tests (coverage for extraction stage)
# ---------------------------------------------------------------------------
class TestExtractAll:
    """Test run_extraction concurrent extraction with error handling."""

    @pytest.mark.asyncio
    async def test_multiple_extractors_combined(self):
        """Items from multiple extractors are combined."""
        items_hn = [_make_extracted_item(title="HN Story", source="hackernews")]
        items_arxiv = [_make_extracted_item(title="ArXiv Paper", source="arxiv")]

        ext_hn = AsyncMock()
        ext_hn.source_name = "hackernews"
        ext_hn.extract.return_value = items_hn

        ext_arxiv = AsyncMock()
        ext_arxiv.source_name = "arxiv"
        ext_arxiv.extract.return_value = items_arxiv

        result = await run_extraction([ext_hn, ext_arxiv], since_hours=24)

        assert len(result) == 2


# ---------------------------------------------------------------------------
# run_pipeline exception path (coverage for exception handler)
# ---------------------------------------------------------------------------
class TestRunPipelineExceptionPath:
    """Test the exception handler in run_pipeline."""

    @pytest.mark.asyncio
    async def test_pipeline_reraises_exception_after_logging(self):
        """When a mid-pipeline exception occurs, it should be logged and re-raised."""
        settings = _mock_settings(
            enabled_sources="hackernews",
            anthropic_api_key="",
        )
        session = _mock_session()
        items = [_make_extracted_item()]

        with (
            _patched_pipeline(settings, items, classify_error=RuntimeError("LLM exploded")),
            pytest.raises(RuntimeError, match="LLM exploded"),
        ):
            await run_pipeline(session)

    @pytest.mark.asyncio
    async def test_pipeline_exception_path_increments_error_metric(self):
        """Pipeline exception should increment error metric."""
        settings = _mock_settings(
            enabled_sources="hackernews",
            anthropic_api_key="",
            enable_news_validation=False,
        )
        session = _mock_session()
        items = [_make_extracted_item()]
        error_runs = pipeline_runs_total.labels(status="error")
        before = error_runs._value.get()

        with (
            _patched_pipeline(
                settings,
                items,
                [_make_classified_item()],
                validate_error=ValueError("Validation crashed"),
            ),
            pytest.raises(ValueError, match="Validation crashed"),
        ):
            await run_pipeline(session)

        assert error_runs._value.get() == before + 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("items", [[], [_make_extracted_item()]], ids=["empty", "success"])
    @pytest.mark.parametrize(
        ("commit_error", "counted_as"),
        [(RuntimeError("db down"), "error"), (asyncio.CancelledError(), "interrupted")],
        ids=["db-error", "cancelled"],
    )
    async def test_run_whose_final_commit_fails_is_counted_once(
        self, items, commit_error, counted_as
    ):
        """#38: the outcome is only counted once its PipelineRun is committed."""

        def counts() -> dict[str, float]:
            statuses = ("success", "degraded", "empty", "error", "interrupted")
            return {s: pipeline_runs_total.labels(status=s)._value.get() for s in statuses}

        settings = _mock_settings(enabled_sources="hackernews", anthropic_api_key="")
        session = _mock_session()
        session.commit.side_effect = [commit_error, None]
        before = counts()
        duration_before = pipeline_duration_seconds._sum.get()

        with (
            _patched_pipeline(settings, items, []),
            patch("src.pipeline.pipeline.store_classified_items", AsyncMock(return_value=0)),
            patch("src.pipeline.pipeline.save_briefing", AsyncMock()),
            patch("src.pipeline.pipeline._persist_interrupted_run", AsyncMock()),
            pytest.raises(type(commit_error)),
        ):
            await run_pipeline(session)

        after = counts()
        assert {s: after[s] - before[s] for s in after if after[s] != before[s]} == {counted_as: 1}
        assert pipeline_duration_seconds._sum.get() == duration_before

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("items", "status", "observed"),
        [([], "empty", 0), ([_make_extracted_item()], "success", 1)],
        ids=["empty", "success"],
    )
    async def test_committed_run_is_counted(self, items, status, observed):
        """#38: moving the metrics after the commit must not lose them."""
        settings = _mock_settings(enabled_sources="hackernews", anthropic_api_key="")
        runs = pipeline_runs_total.labels(status=status)
        before = runs._value.get()

        with (
            _patched_pipeline(settings, items, []),
            patch("src.pipeline.pipeline.pipeline_duration_seconds") as duration,
        ):
            await run_pipeline(_mock_session())

        assert runs._value.get() == before + 1
        assert duration.observe.call_count == observed

    @pytest.mark.asyncio
    async def test_rolls_back_before_persisting_error_run(self):
        """#4: an IntegrityError (e.g. from the old save_briefing race)
        leaves the session's transaction aborted. Without a rollback first,
        the error PipelineRun's own commit() would ALSO fail against the
        aborted transaction, and the run would vanish silently instead of
        being recorded as `error`."""
        from sqlalchemy.exc import IntegrityError, PendingRollbackError

        class _AbortedTransactionSession:
            """Minimal stub reproducing real SQLAlchemy/asyncpg behavior:
            commit() (and any further execute()) raises until rollback() is
            called -- unlike a plain AsyncMock, which would let commit()
            succeed unconditionally and hide the bug this test targets."""

            def __init__(self) -> None:
                self.added: list[object] = []
                self._aborted = True
                self.durably_committed = False
                self.rollback_calls = 0

            def add(self, obj: object) -> None:
                self.added.append(obj)

            async def execute(self, *args, **kwargs):
                raise IntegrityError("boom", {}, Exception("unique constraint"))

            async def commit(self) -> None:
                if self._aborted:
                    raise PendingRollbackError(
                        "This Session's transaction has been rolled back due to a "
                        "previous exception during flush."
                    )
                self.durably_committed = True

            async def rollback(self) -> None:
                self.rollback_calls += 1
                self._aborted = False

        settings = _mock_settings(
            enabled_sources="hackernews",
            anthropic_api_key="",
            enable_news_validation=False,
        )
        session = _AbortedTransactionSession()
        items = [_make_extracted_item()]
        classified = [_make_classified_item()]

        with (
            _patched_pipeline(settings, items, classified),
            pytest.raises(IntegrityError),
        ):
            await run_pipeline(session)

        assert session.rollback_calls == 1
        assert session.durably_committed is True
        assert any(getattr(r, "status", None) == "error" for r in session.added)

    @pytest.mark.asyncio
    async def test_cancelled_error_persists_interrupted_run_and_propagates(self):
        """#7: SIGTERM during a deploy raises CancelledError mid-pipeline.
        It must be persisted as `interrupted` (on a NEW session -- the one
        passed into run_pipeline may be mid-query) and always re-raised,
        never swallowed into a fake success."""
        settings = _mock_settings(
            enabled_sources="hackernews",
            anthropic_api_key="",
            enable_news_validation=False,
        )
        session = _mock_session()

        new_session = AsyncMock()
        new_session.add = MagicMock()  # session.add() is sync in the real API
        new_session_cm = AsyncMock()
        new_session_cm.__aenter__ = AsyncMock(return_value=new_session)
        new_session_cm.__aexit__ = AsyncMock(return_value=False)
        factory = MagicMock(return_value=new_session_cm)

        with (
            patch("src.pipeline.pipeline.get_settings", return_value=settings),
            patch("src.pipeline.pipeline.get_session_factory", return_value=factory),
            patch(
                "src.pipeline.pipeline.run_extraction",
                new_callable=AsyncMock,
                side_effect=asyncio.CancelledError(),
            ),
            pytest.raises(asyncio.CancelledError),
        ):
            await run_pipeline(session)

        # The original (possibly mid-query) session must not be reused.
        session.add.assert_not_called()
        new_session.add.assert_called_once()
        run = new_session.add.call_args[0][0]
        assert run.status == "interrupted"
        new_session.commit.assert_called_once()

    @pytest.mark.asyncio
    async def test_cancelled_error_still_propagates_when_interrupted_save_fails(self):
        """M1 (review pipeline-runs-robustez): if persisting the `interrupted`
        PipelineRun itself fails (DB down, timeout...), the CancelledError
        must still propagate -- cancellation must never look like a
        successful run, not even when its own bookkeeping fails."""
        settings = _mock_settings(
            enabled_sources="hackernews",
            anthropic_api_key="",
            enable_news_validation=False,
        )
        session = _mock_session()

        with (
            patch("src.pipeline.pipeline.get_settings", return_value=settings),
            patch(
                "src.pipeline.pipeline.run_extraction",
                new_callable=AsyncMock,
                side_effect=asyncio.CancelledError(),
            ),
            patch(
                "src.pipeline.pipeline._persist_interrupted_run",
                new_callable=AsyncMock,
                side_effect=RuntimeError("db down"),
            ),
            patch("src.pipeline.pipeline.logger") as mock_logger,
            pytest.raises(asyncio.CancelledError),
        ):
            await run_pipeline(session)

        mock_logger.warning.assert_any_call("pipeline_interrupted_run_save_failed", exc_info=True)


# ---------------------------------------------------------------------------
# Edge-case tests (M9 Task 6)
# ---------------------------------------------------------------------------
class TestPipelineEdgeCases:
    """Edge-case scenarios for pipeline orchestration."""

    @pytest.mark.asyncio
    async def test_classifier_returns_empty(self):
        """When classifier returns [], pipeline continues with 0 items and returns True."""
        settings = _mock_settings(
            enabled_sources="hackernews",
            anthropic_api_key="",
            enable_news_validation=False,
            embedding_api_key="",
        )
        session = _mock_session()
        items = [_make_extracted_item()]

        with (
            _patched_pipeline(settings, items, []),
            patch(
                "src.pipeline.pipeline.store_classified_items",
                new_callable=AsyncMock,
                return_value=0,
            ) as mock_store,
            patch("src.pipeline.pipeline.save_briefing", new_callable=AsyncMock) as mock_briefing,
        ):
            result = await run_pipeline(session)

        assert result is True
        mock_store.assert_called_once_with(session, [])
        # Briefing should still be saved with items_stored=0
        mock_briefing.assert_called_once()
        assert mock_briefing.call_args[1]["items_stored"] == 0
        assert mock_briefing.call_args[1]["trending_count"] == 0

    @pytest.mark.asyncio
    async def test_validator_filters_all(self):
        """When validator returns [], pipeline still succeeds with 0 stored items."""
        settings = _mock_settings(
            enabled_sources="hackernews",
            anthropic_api_key="",
            enable_news_validation=True,
            embedding_api_key="",
        )
        session = _mock_session()
        items = [_make_extracted_item()]
        classified = [_make_classified_item()]

        with (
            _patched_pipeline(settings, items, classified, validated=[]) as stages,
            patch(
                "src.pipeline.pipeline.store_classified_items",
                new_callable=AsyncMock,
                return_value=0,
            ) as mock_store,
            patch("src.pipeline.pipeline.save_briefing", new_callable=AsyncMock) as mock_briefing,
        ):
            result = await run_pipeline(session)

        assert result is True
        stages.validate.assert_called_once_with(classified)
        mock_store.assert_called_once_with(session, [])
        assert mock_briefing.call_args[1]["trending_count"] == 0

    @pytest.mark.asyncio
    async def test_store_integrity_error_propagates(self):
        """IntegrityError during DB insert propagates out of run_pipeline."""
        from sqlalchemy.exc import IntegrityError

        settings = _mock_settings(
            enabled_sources="hackernews",
            anthropic_api_key="",
            enable_news_validation=False,
        )
        session = _mock_session()
        items = [_make_extracted_item()]
        classified = [_make_classified_item()]

        # Make session.execute raise IntegrityError (e.g., a non-content_hash constraint)
        session.execute = AsyncMock(
            side_effect=IntegrityError("duplicate key", {}, Exception("unique constraint")),
        )

        with (
            _patched_pipeline(settings, items, classified),
            pytest.raises(IntegrityError),
        ):
            await run_pipeline(session)

    @pytest.mark.asyncio
    async def test_embedding_skipped_when_api_key_not_set(self):
        """Embedding step is skipped entirely when embedding_api_key is empty."""
        settings = _mock_settings(
            enabled_sources="hackernews",
            anthropic_api_key="",
            enable_news_validation=False,
            embedding_api_key="",  # <-- no key
        )
        session = _mock_session()
        items = [_make_extracted_item()]
        classified = [_make_classified_item()]

        with (
            _patched_pipeline(settings, items, classified),
            patch(
                "src.pipeline.pipeline.embed_new_items_with_status", new_callable=AsyncMock
            ) as mock_embed,
        ):
            result = await run_pipeline(session)

        assert result is True
        # embed_new_items_with_status should NOT have been called
        mock_embed.assert_not_called()

    @pytest.mark.asyncio
    async def test_embedding_failure_marks_run_degraded(self):
        """#9: a failed embedding batch degrades the run but doesn't lose
        the already-stored items or fail the run outright."""
        settings = _mock_settings(
            enabled_sources="hackernews",
            anthropic_api_key="",
            enable_news_validation=False,
            embedding_api_key="sk-embed-test",
        )
        session = _mock_session()
        items = [_make_extracted_item()]
        classified = [_make_classified_item()]

        with (
            _patched_pipeline(settings, items, classified),
            patch(
                "src.pipeline.pipeline.store_classified_items",
                new_callable=AsyncMock,
                return_value=1,
            ),
            patch("src.pipeline.pipeline.save_briefing", new_callable=AsyncMock),
            patch(
                "src.pipeline.pipeline.embed_new_items_with_status",
                new_callable=AsyncMock,
                return_value=(0, True),  # nothing embedded, batch failed
            ),
        ):
            result = await run_pipeline(session)

        assert result is True
        run = session.add.call_args[0][0]
        assert run.status == "degraded"
        assert run.items_stored == 1  # items are NOT lost when embeddings fail


# ---------------------------------------------------------------------------
# get_extractors with sources filter (Task 3)
# ---------------------------------------------------------------------------
class TestGetExtractorsWithFilter:
    """get_extractors with sources filter parameter."""

    def test_filter_to_multiple_sources(self):
        settings = _mock_settings(enabled_sources="hackernews,arxiv,reddit,rss")
        with patch("src.pipeline.stages.extract.get_settings", return_value=settings):
            extractors = get_extractors(sources=["hackernews", "reddit"])
        assert len(extractors) == 2
        names = [e.source_name for e in extractors]
        assert "hackernews" in names
        assert "reddit" in names

    def test_filter_source_not_enabled_returns_empty(self):
        settings = _mock_settings(enabled_sources="hackernews")
        with patch("src.pipeline.stages.extract.get_settings", return_value=settings):
            extractors = get_extractors(sources=["reddit"])
        assert extractors == []


# ---------------------------------------------------------------------------
# run_pipeline with sources parameter (Task 3)
# ---------------------------------------------------------------------------
class TestRunPipelineWithSources:
    """run_pipeline with sources parameter."""

    @pytest.mark.asyncio
    async def test_pipeline_passes_sources_to_get_extractors(self):
        settings = _mock_settings(
            enabled_sources="hackernews,reddit",
            anthropic_api_key="",
            enable_news_validation=False,
            embedding_api_key="",
        )
        session = _mock_session()
        items = [_make_extracted_item()]
        classified = [_make_classified_item()]

        with (
            _patched_pipeline(settings, items, classified),
            patch("src.pipeline.pipeline.get_extractors") as mock_get_ext,
        ):
            mock_ext = MagicMock()
            mock_ext.source_name = "hackernews"
            mock_get_ext.return_value = [mock_ext]

            result = await run_pipeline(session, sources=["hackernews"])

        assert result is True
        mock_get_ext.assert_called_once_with(sources=["hackernews"])


# ---------------------------------------------------------------------------
# since_hours override (Task 3 -- per-tier extraction windows)
# ---------------------------------------------------------------------------
class TestPipelineSinceHoursOverride:
    """Verify run_extraction uses the since_hours parameter."""

    @pytest.mark.asyncio
    async def test_extract_all_uses_custom_since_hours(self):
        mock_extractor = AsyncMock()
        mock_extractor.source_name = "hackernews"
        mock_extractor.extract = AsyncMock(return_value=[])

        await run_extraction([mock_extractor], since_hours=1)

        mock_extractor.extract.assert_called_once_with(since_hours=1)
