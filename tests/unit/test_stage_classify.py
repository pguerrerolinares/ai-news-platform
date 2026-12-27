"""Tests for src.pipeline.stages.classify — two-phase classification stage."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from src.classifiers.base import ClassifiedItem
from src.extractors.base import ExtractedItem
from src.pipeline.stages.classify import _warn_no_llm_api_key, run_classification


def _mock_settings(**overrides):
    from src.core.config import Settings

    defaults = {
        "enabled_sources": "hackernews",
        "anthropic_api_key": "",
    }
    defaults.update(overrides)
    return Settings(**defaults)


def _make_item(title="New GPT model release", source="hackernews", url="https://example.com"):
    """Item with 1-2 keyword matches (ambiguous → sent to LLM)."""
    return ExtractedItem(title=title, source=source, url=url, score=100)


def _make_no_match_item():
    """Item with 0 keyword matches (auto-rejected)."""
    return ExtractedItem(
        title="Best pizza recipe for dinner tonight",
        source="hackernews",
        url="https://example.com/pizza",
        score=10,
    )


def _make_classified(item, topic="models"):
    return ClassifiedItem(
        item=item,
        topic=topic,
        relevance_score=0.9,
        summary="Test summary",
    )


class TestRunClassification:
    @pytest.mark.parametrize(
        "title",
        [
            "New model",  # 1 keyword of "models"
            "GPT LLM model",  # 3
            "GPT LLM model benchmark",  # 4, dropped before #49
            "GPT LLM model benchmark training",  # 5, dropped before #49
            "GPT-5 LLM achieves SOTA on MMLU benchmark with transformer architecture",  # 7
        ],
    )
    async def test_every_item_with_a_keyword_reaches_the_llm(self, title):
        settings = _mock_settings(anthropic_api_key="sk-test")
        item = _make_item(title=title)

        with (
            patch("src.pipeline.stages.classify.get_settings", return_value=settings),
            patch("src.pipeline.stages.classify.LLMClassifier") as mock_cls,
        ):
            mock_cls.return_value.classify = AsyncMock(return_value=[])
            await run_classification([item])

        mock_cls.return_value.classify.assert_awaited_once_with([item])

    async def test_keyword_anywhere_in_the_text_the_llm_reads_is_enough(self):
        settings = _mock_settings(anthropic_api_key="sk-test")
        item = _make_no_match_item()
        item.article_text = "pizza " * 250 + "transformer"

        with (
            patch("src.pipeline.stages.classify.get_settings", return_value=settings),
            patch("src.pipeline.stages.classify.LLMClassifier") as mock_cls,
        ):
            mock_cls.return_value.classify = AsyncMock(return_value=[])
            await run_classification([item])

        mock_cls.return_value.classify.assert_awaited_once_with([item])

    async def test_no_match_auto_rejected(self):
        """Items with 0 keyword matches are rejected without LLM."""
        settings = _mock_settings(anthropic_api_key="sk-test")
        item = _make_no_match_item()

        with patch("src.pipeline.stages.classify.get_settings", return_value=settings):
            result = await run_classification([item])

        assert len(result) == 0

    async def test_ambiguous_sent_to_llm(self):
        """Items with 1-2 keyword matches go to LLM classifier."""
        settings = _mock_settings(anthropic_api_key="sk-test")
        item = _make_item()  # 1-2 matches

        with (
            patch("src.pipeline.stages.classify.get_settings", return_value=settings),
            patch("src.pipeline.stages.classify.LLMClassifier") as mock_cls,
        ):
            mock_instance = AsyncMock()
            mock_instance.classify = AsyncMock(return_value=[_make_classified(item)])
            mock_cls.return_value = mock_instance
            result = await run_classification([item])

        mock_cls.assert_called_once()
        assert len(result) >= 1

    async def test_ambiguous_uses_keyword_when_no_api_key(self):
        """Without API key, ambiguous items fall back to KeywordClassifier."""
        settings = _mock_settings(anthropic_api_key="")
        item = _make_item()

        with (
            patch("src.pipeline.stages.classify.get_settings", return_value=settings),
            patch("src.pipeline.stages.classify.KeywordClassifier") as mock_cls,
        ):
            mock_instance = AsyncMock()
            mock_instance.classify = AsyncMock(return_value=[_make_classified(item)])
            mock_cls.return_value = mock_instance
            result = await run_classification([item])

        mock_cls.assert_called_once()
        assert len(result) >= 1

    async def test_returns_empty_for_empty_input(self):
        settings = _mock_settings()
        with patch("src.pipeline.stages.classify.get_settings", return_value=settings):
            result = await run_classification([])
        assert result == []


class TestWarnNoApiKeyOnce:
    """#32: warn once per process when falling back to KeywordClassifier for lack of key."""

    @pytest.fixture(autouse=True)
    def _reset_cache(self):
        _warn_no_llm_api_key.cache_clear()
        yield
        _warn_no_llm_api_key.cache_clear()

    async def test_two_runs_without_api_key_warn_only_once(self):
        settings = _mock_settings(anthropic_api_key="")
        item = _make_item()

        with (
            patch("src.pipeline.stages.classify.get_settings", return_value=settings),
            patch("src.pipeline.stages.classify.KeywordClassifier") as mock_cls,
            patch("src.pipeline.stages.classify.logger") as mock_logger,
        ):
            mock_instance = AsyncMock()
            mock_instance.classify = AsyncMock(return_value=[_make_classified(item)])
            mock_cls.return_value = mock_instance

            await run_classification([item])
            await run_classification([item])

        warn_events = [call.args[0] for call in mock_logger.warning.call_args_list]
        assert warn_events.count("classifier_no_llm_api_key_using_keyword_fallback") == 1

    async def test_with_api_key_never_warns(self):
        settings = _mock_settings(anthropic_api_key="sk-test")
        item = _make_item()

        with (
            patch("src.pipeline.stages.classify.get_settings", return_value=settings),
            patch("src.pipeline.stages.classify.LLMClassifier") as mock_cls,
            patch("src.pipeline.stages.classify.logger") as mock_logger,
        ):
            mock_instance = AsyncMock()
            mock_instance.classify = AsyncMock(return_value=[_make_classified(item)])
            mock_cls.return_value = mock_instance

            await run_classification([item])

        warn_events = [call.args[0] for call in mock_logger.warning.call_args_list]
        assert "classifier_no_llm_api_key_using_keyword_fallback" not in warn_events
