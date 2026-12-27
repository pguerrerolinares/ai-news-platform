"""Tests for the embedding step in the pipeline."""

from __future__ import annotations

import asyncio
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

from src.core.config import Settings
from src.pipeline.stages.store import embed_new_items, embed_new_items_with_status


def _mock_settings(**overrides):
    defaults = {
        "embedding_api_key": "sk-test",
        "embedding_base_url": "https://api.openai.com/v1",
        "embedding_model": "text-embedding-3-small",
    }
    defaults.update(overrides)
    return Settings(**defaults)


def _make_item(title: str = "Test", summary: str | None = "Summary"):
    item = MagicMock()
    item.id = uuid.uuid4()
    item.title = title
    item.summary = summary
    return item


def _make_session():
    """Create a mock session with sync add() and async execute/commit/rollback."""
    session = MagicMock()
    session.execute = AsyncMock()
    session.commit = AsyncMock()
    session.rollback = AsyncMock()
    return session


def _make_embed_service() -> MagicMock:
    """Mock an EmbeddingService: prepare_text is a sync staticmethod in the real
    class (see src/rag/embeddings.py), only embed_batch is async. A plain
    ``AsyncMock()`` makes every attribute — including prepare_text — async by
    default, so calling it synchronously (as embed_new_items does) creates a
    coroutine that is never awaited (RuntimeWarning: coroutine ... was never
    awaited). Using MagicMock as the base and only marking embed_batch async
    matches the real interface and exercises the actual sync call path.
    """
    service = MagicMock()
    service.embed_batch = AsyncMock()
    return service


class TestEmbedNewItems:
    async def test_embeds_items_without_embeddings(self):
        session = _make_session()
        items = [_make_item("Title 1"), _make_item("Title 2")]
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = items
        session.execute.return_value = mock_result

        mock_embed_service = _make_embed_service()
        mock_embed_service.embed_batch.return_value = [[0.1] * 512, [0.2] * 512]
        mock_embed_service.prepare_text.side_effect = lambda t, s: f"{t}\n{s}" if s else t

        with patch("src.pipeline.stages.store.get_settings", return_value=_mock_settings()):
            count = await embed_new_items(session, mock_embed_service)
        assert count == 2
        mock_embed_service.embed_batch.assert_called_once()

    async def test_skips_when_no_items(self):
        session = _make_session()
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        session.execute.return_value = mock_result

        mock_embed_service = _make_embed_service()

        with patch("src.pipeline.stages.store.get_settings", return_value=_mock_settings()):
            count = await embed_new_items(session, mock_embed_service)
        assert count == 0
        mock_embed_service.embed_batch.assert_not_called()

    async def test_handles_embedding_error(self):
        session = _make_session()
        items = [_make_item()]
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = items
        session.execute.return_value = mock_result

        mock_embed_service = _make_embed_service()
        mock_embed_service.prepare_text.return_value = "Title\nSummary"
        mock_embed_service.embed_batch.side_effect = Exception("API error")

        with patch("src.pipeline.stages.store.get_settings", return_value=_mock_settings()):
            count = await embed_new_items(session, mock_embed_service)
        assert count == 0

    async def test_commits_after_storing(self):
        session = _make_session()
        items = [_make_item()]
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = items
        session.execute.return_value = mock_result

        mock_embed_service = _make_embed_service()
        mock_embed_service.embed_batch.return_value = [[0.1] * 512]
        mock_embed_service.prepare_text.return_value = "Title\nSummary"

        with patch("src.pipeline.stages.store.get_settings", return_value=_mock_settings()):
            await embed_new_items(session, mock_embed_service)
        session.commit.assert_called_once()

    async def test_rollback_on_error(self):
        session = _make_session()
        items = [_make_item()]
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = items
        session.execute.return_value = mock_result

        mock_embed_service = _make_embed_service()
        mock_embed_service.prepare_text.return_value = "Title"
        mock_embed_service.embed_batch.side_effect = Exception("fail")

        with patch("src.pipeline.stages.store.get_settings", return_value=_mock_settings()):
            await embed_new_items(session, mock_embed_service)
        session.rollback.assert_called_once()


class TestEmbedNewItemsWithStatus:
    """#9: embed_new_items alone can't tell "nothing to embed" apart from
    "the batch failed" -- both returned 0. embed_new_items_with_status adds
    the (count, failed) signal that run_pipeline uses to mark a run
    `degraded` instead of `success` when embeddings failed.
    """

    async def test_no_items_returns_zero_not_failed(self):
        """Nothing to embed is a healthy outcome, not a failure."""
        session = _make_session()
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        session.execute.return_value = mock_result

        mock_embed_service = AsyncMock()

        with patch("src.pipeline.stages.store.get_settings", return_value=_mock_settings()):
            count, failed = await embed_new_items_with_status(session, mock_embed_service)

        assert (count, failed) == (0, False)

    async def test_success_returns_count_not_failed(self):
        session = _make_session()
        items = [_make_item("Title 1"), _make_item("Title 2")]
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = items
        session.execute.return_value = mock_result

        mock_embed_service = AsyncMock()
        mock_embed_service.embed_batch.return_value = [[0.1] * 512, [0.2] * 512]
        mock_embed_service.prepare_text.side_effect = lambda t, s: f"{t}\n{s}" if s else t

        with patch("src.pipeline.stages.store.get_settings", return_value=_mock_settings()):
            count, failed = await embed_new_items_with_status(session, mock_embed_service)

        assert (count, failed) == (2, False)

    async def test_batch_error_returns_zero_and_failed_true(self):
        """This is the case embed_new_items alone can't signal: a failed
        batch (rolled back) must be distinguishable from "nothing to embed",
        since only the former should degrade the pipeline run."""
        session = _make_session()
        items = [_make_item()]
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = items
        session.execute.return_value = mock_result

        mock_embed_service = AsyncMock()
        mock_embed_service.prepare_text.return_value = "Title\nSummary"
        mock_embed_service.embed_batch.side_effect = Exception("API error")

        with patch("src.pipeline.stages.store.get_settings", return_value=_mock_settings()):
            count, failed = await embed_new_items_with_status(session, mock_embed_service)

        assert (count, failed) == (0, True)
        session.rollback.assert_called_once()

    async def test_hung_provider_fails_the_batch_and_releases_the_locks(self):
        """#19: other runs wait on this one's locks while the provider answers."""

        async def hang(_texts: list[str]) -> None:
            await asyncio.Event().wait()

        session = _make_session()
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [_make_item()]
        session.execute.return_value = mock_result

        mock_embed_service = _make_embed_service()
        mock_embed_service.prepare_text.return_value = "Title"
        mock_embed_service.embed_batch.side_effect = hang

        with (
            patch("src.pipeline.stages.store.get_settings", return_value=_mock_settings()),
            patch("src.pipeline.stages.store._EMBED_TIMEOUT_SECONDS", 0.01),
        ):
            result = await asyncio.wait_for(
                embed_new_items_with_status(session, mock_embed_service), timeout=5
            )

        assert result == (0, True)
        session.rollback.assert_called_once()

    async def test_embed_new_items_wrapper_keeps_int_return_type(self):
        """embed_new_items must keep returning a bare int -- scripts/recover_outage.py
        (parallel branch feat/backfill-outage) and scripts/backfill.py depend on it."""
        session = _make_session()
        items = [_make_item()]
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = items
        session.execute.return_value = mock_result

        mock_embed_service = AsyncMock()
        mock_embed_service.prepare_text.return_value = "Title\nSummary"
        mock_embed_service.embed_batch.side_effect = Exception("API error")

        with patch("src.pipeline.stages.store.get_settings", return_value=_mock_settings()):
            result = await embed_new_items(session, mock_embed_service)

        assert result == 0
        assert isinstance(result, int)
