"""Tests for the LLM-based classifier."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import anthropic
import httpx2
import pytest

from src.classifiers.base import ClassifiedItem
from src.classifiers.llm import (
    BATCH_SIZE,
    MAX_RETRIES,
    REQUEST_TIMEOUT_SECONDS,
    LLMClassifier,
    LLMParseError,
    _build_prompt,
    _parse_llm_json,
    llm_call,
)
from src.core.config import Settings
from tests.factories import make_extracted_item


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _make_settings(**overrides) -> Settings:
    defaults = {
        "topics": "models,tools,papers,products,open_source,agents,regulation",
        "min_relevance_score": 0.8,
        "anthropic_api_key": "test-key",
        "anthropic_model": "test-model",
    }
    defaults.update(overrides)
    return Settings(**defaults)


def _response(text: str, stop_reason: str = "end_turn") -> SimpleNamespace:
    """A Messages API response: thinking comes first, so text must be read by block type."""
    return SimpleNamespace(
        stop_reason=stop_reason,
        content=[
            SimpleNamespace(type="thinking", thinking=""),
            SimpleNamespace(type="text", text=text),
        ],
    )


def _make_mock_client(response_content: str) -> MagicMock:
    """Create a mock AsyncAnthropic client that returns the given content."""
    mock_client = MagicMock(spec=anthropic.AsyncAnthropic)
    mock_client.messages = MagicMock()
    mock_client.messages.create = AsyncMock(return_value=_response(response_content))
    return mock_client


def _make_llm_response(items: list[dict]) -> str:
    return json.dumps(items)


def _config_errors() -> list[anthropic.APIStatusError]:
    """Errors that neither retries nor the keyword fallback can fix."""
    return [
        anthropic.NotFoundError(
            message="model not found", response=MagicMock(status_code=404), body=None
        ),
        anthropic.BadRequestError(
            message="invalid parameter", response=MagicMock(status_code=400), body=None
        ),
        anthropic.AuthenticationError(
            message="invalid api key", response=MagicMock(status_code=401), body=None
        ),
        anthropic.EnforcedSpendLimitReachedError(
            message="spend cap reached", response=MagicMock(status_code=429), body=None
        ),
    ]


# ---------------------------------------------------------------------------
# _parse_llm_json
# ---------------------------------------------------------------------------
class TestParseLlmJson:
    def test_clean_json(self):
        raw = '[{"idx": 0, "is_news": true, "topic": "models", "relevance": 0.9}]'
        result = _parse_llm_json(raw)
        assert len(result) == 1
        assert result[0]["topic"] == "models"

    def test_json_with_code_fences(self):
        raw = '```json\n[{"idx": 0, "is_news": true}]\n```'
        result = _parse_llm_json(raw)
        assert len(result) == 1

    def test_json_with_bare_code_fences(self):
        raw = '```\n[{"idx": 0, "is_news": true}]\n```'
        result = _parse_llm_json(raw)
        assert len(result) == 1

    def test_json_with_surrounding_text(self):
        raw = 'Here is the result:\n[{"idx": 0, "is_news": true}]\nDone.'
        result = _parse_llm_json(raw)
        assert len(result) == 1

    def test_invalid_json_raises_parse_error(self):
        """Garbage text with no array must not be silently swallowed as []."""
        with pytest.raises(LLMParseError):
            _parse_llm_json("not valid json at all")

    def test_json_object_not_array_raises_parse_error(self):
        """A valid JSON value that isn't an array is still a parse failure."""
        with pytest.raises(LLMParseError):
            _parse_llm_json('{"idx": 0}')

    def test_empty_array(self):
        """Only a literal, valid JSON array -- including "[]" -- is success."""
        result = _parse_llm_json("[]")
        assert result == []

    def test_multiline_json(self):
        raw = """[
  {"idx": 0, "is_news": true, "topic": "models", "relevance": 0.85},
  {"idx": 1, "is_news": false}
]"""
        result = _parse_llm_json(raw)
        assert len(result) == 2


# ---------------------------------------------------------------------------
# _build_prompt
# ---------------------------------------------------------------------------
class TestBuildPrompt:
    def test_prompt_contains_items(self):
        items = [
            make_extracted_item(title="GPT-5 Released", source="hackernews", score=100),
            make_extracted_item(title="New Paper on ArXiv", source="arxiv", score=0),
        ]
        prompt = _build_prompt(items, "- models: description")
        assert "GPT-5 Released" in prompt
        assert "New Paper on ArXiv" in prompt
        assert "[0]" in prompt
        assert "[1]" in prompt

    def test_prompt_contains_topics_info(self):
        prompt = _build_prompt(
            [make_extracted_item()],
            '- "models": New models\n- "papers": Academic papers',
        )
        assert "models" in prompt
        assert "papers" in prompt

    def test_prompt_contains_classification_rules(self):
        prompt = _build_prompt([make_extracted_item()], "topics")
        assert "is_news" in prompt
        assert "REJECT" in prompt
        assert "ACCEPT" in prompt
        assert "RELEVANCE SCORING" in prompt

    def test_prompt_contains_anchor_examples(self):
        """Prompt should use concrete anchor examples for relevance scoring."""
        items = [make_extracted_item(title="Test", source="github")]
        prompt = _build_prompt(items, "models: AI models")
        assert "OpenAI releases GPT-5" in prompt
        assert "FORCED DISTRIBUTION" in prompt
        assert "MUST NOT give more than" in prompt

    def test_prompt_batch_size_in_text(self):
        items = [make_extracted_item(title=f"Item {i}") for i in range(3)]
        prompt = _build_prompt(items, "topics")
        assert "Classify these 3 items" in prompt


# ---------------------------------------------------------------------------
# llm_call
# ---------------------------------------------------------------------------
class TestLlmCall:
    async def test_returns_text_and_skips_thinking_blocks(self):
        client = _make_mock_client("test response")
        result = await llm_call(client, "model", "system", "prompt", effort="low")
        assert result == "test response"
        client.messages.create.assert_awaited_once()

    @pytest.mark.parametrize("stop_reason", ["refusal", "max_tokens"])
    async def test_incomplete_response_raises(self, stop_reason):
        """Both arrive as HTTP 200; partial text must not pass as an answer."""
        client = _make_mock_client("")
        client.messages.create = AsyncMock(return_value=_response("[]", stop_reason))
        with pytest.raises(LLMParseError, match=stop_reason):
            await llm_call(client, "model", "system", "prompt", effort="low")


def _wire_client(*responses: tuple[int, dict]) -> tuple[anthropic.AsyncAnthropic, list[dict]]:
    """Real SDK client over a fake transport: checks the actual request and error mapping."""
    sent: list[dict] = []
    queue = list(responses)

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(json.loads(request.content))
        status, body = queue.pop(0)
        return httpx2.Response(status, json=body, headers={"retry-after-ms": "1"})

    client = anthropic.AsyncAnthropic(
        api_key="test-key",
        max_retries=MAX_RETRIES,
        http_client=anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler)),
    )
    return client, sent


def _wire_error(error_type: str, **details: str) -> dict:
    error = {"type": error_type, "message": "x", "details": details or None}
    return {"type": "error", "error": error}


_WIRE_OK = {
    "id": "msg_1",
    "type": "message",
    "role": "assistant",
    "model": "claude-haiku-5-5",
    "content": [{"type": "text", "text": "[]"}],
    "stop_reason": "end_turn",
    "stop_sequence": None,
    "usage": {"input_tokens": 1, "output_tokens": 1},
}


class TestAgainstRealSdk:
    @pytest.fixture(autouse=True)
    def _patch_settings(self):
        with (
            patch("src.classifiers.llm.get_settings", return_value=_make_settings()),
            patch("src.classifiers.keyword.get_settings", return_value=_make_settings()),
        ):
            yield

    async def test_request_body(self):
        client, sent = _wire_client((200, _WIRE_OK))
        await LLMClassifier(client=client).classify([make_extracted_item()])
        body = sent[0]
        assert body["model"] == "test-model"
        assert body["output_config"] == {"effort": "low"}
        assert [m["role"] for m in body["messages"]] == ["user"]
        assert "untrusted data" in body["system"]
        # Haiku 5.5 rejects sampling parameters with a 400.
        assert not {"temperature", "top_p", "top_k"} & body.keys()

    async def test_overload_is_retried(self):
        client, sent = _wire_client((529, _wire_error("overloaded_error")), (200, _WIRE_OK))
        assert await LLMClassifier(client=client).classify([make_extracted_item()]) == []
        assert len(sent) == 2

    async def test_no_credit_fails_the_run_without_retrying(self):
        client, sent = _wire_client((402, _wire_error("billing_error")))
        with pytest.raises(anthropic.APIStatusError):
            await LLMClassifier(client=client).classify([make_extracted_item()])
        assert len(sent) == 1

    async def test_spend_cap_429_fails_the_run(self):
        cap = _wire_error("rate_limit_error", error_code="enforced_spend_limit_reached")
        client, _ = _wire_client(*[(429, cap)] * (MAX_RETRIES + 1))
        with pytest.raises(anthropic.EnforcedSpendLimitReachedError):
            await LLMClassifier(client=client).classify([make_extracted_item()])


# ---------------------------------------------------------------------------
# LLMClassifier.classify()
# ---------------------------------------------------------------------------
class TestLLMClassifier:
    @pytest.fixture(autouse=True)
    def _patch_settings(self):
        with (
            patch(
                "src.classifiers.llm.get_settings",
                return_value=_make_settings(),
            ),
            patch(
                "src.classifiers.keyword.get_settings",
                return_value=_make_settings(),
            ),
        ):
            yield

    def _make_classifier(self, response_content: str) -> tuple[LLMClassifier, MagicMock]:
        client = _make_mock_client(response_content)
        classifier = LLMClassifier(client=client)
        return classifier, client

    async def test_classify_single_item(self):
        response = _make_llm_response(
            [
                {
                    "idx": 0,
                    "is_news": True,
                    "topic": "models",
                    "relevance": 0.9,
                    "summary": "Nuevo modelo GPT-5 con mejoras significativas",
                },
            ]
        )
        classifier, _ = self._make_classifier(response)
        items = [
            make_extracted_item(
                title="GPT-5 Released",
                text="OpenAI releases GPT-5 with major improvements",
                score=200,
            )
        ]
        results = await classifier.classify(items)
        assert len(results) == 1
        assert results[0].topic == "models"
        assert results[0].relevance_score == 0.9
        assert results[0].summary == "Nuevo modelo GPT-5 con mejoras significativas"
        assert isinstance(results[0], ClassifiedItem)

    async def test_classify_filters_not_news(self):
        response = _make_llm_response(
            [
                {"idx": 0, "is_news": False},
                {
                    "idx": 1,
                    "is_news": True,
                    "topic": "models",
                    "relevance": 0.85,
                    "summary": "Resumen de prueba",
                },
            ]
        )
        classifier, _ = self._make_classifier(response)
        items = [
            make_extracted_item(title="Just an opinion"),
            make_extracted_item(title="GPT-5 Released"),
        ]
        results = await classifier.classify(items)
        assert len(results) == 1
        assert results[0].item.title == "GPT-5 Released"

    async def test_classify_filters_below_min_relevance(self):
        response = _make_llm_response(
            [
                {
                    "idx": 0,
                    "is_news": True,
                    "topic": "models",
                    "relevance": 0.75,
                    "summary": "Resumen",
                },
            ]
        )
        classifier, _ = self._make_classifier(response)
        items = [make_extracted_item(title="Minor update")]
        results = await classifier.classify(items)
        assert len(results) == 0  # 0.75 < 0.8 threshold

    async def test_classify_filters_disabled_topics(self):
        with patch(
            "src.classifiers.llm.get_settings",
            return_value=_make_settings(topics="papers,agents"),
        ):
            response = _make_llm_response(
                [
                    {
                        "idx": 0,
                        "is_news": True,
                        "topic": "models",
                        "relevance": 0.9,
                        "summary": "Resumen",
                    },
                ]
            )
            classifier, _ = self._make_classifier(response)
            items = [make_extracted_item(title="GPT-5")]
            results = await classifier.classify(items)
            assert len(results) == 0  # models not in enabled topics

    async def test_classify_empty_list(self):
        classifier, _ = self._make_classifier("[]")
        results = await classifier.classify([])
        assert results == []

    async def test_classify_batching(self):
        """Items are processed in batches of BATCH_SIZE."""
        response = _make_llm_response(
            [
                {
                    "idx": i,
                    "is_news": True,
                    "topic": "models",
                    "relevance": 0.9,
                    "summary": f"Resumen {i}",
                }
                for i in range(BATCH_SIZE)
            ]
        )
        client = _make_mock_client(response)
        classifier = LLMClassifier(client=client)

        items = [
            make_extracted_item(
                title=f"GPT model {i} with LLM transformer architecture SOTA MMLU benchmark",
                url=f"https://example.com/{i}",
                score=100,
            )
            for i in range(BATCH_SIZE + 3)
        ]

        # The second batch returns results for indices 0-2
        response2 = _make_llm_response(
            [
                {
                    "idx": i,
                    "is_news": True,
                    "topic": "models",
                    "relevance": 0.9,
                    "summary": f"Resumen batch2 {i}",
                }
                for i in range(3)
            ]
        )
        client.messages.create = AsyncMock(
            side_effect=[
                _response(response),
                _response(response2),
            ]
        )

        results = await classifier.classify(items)
        assert client.messages.create.call_count == 2
        assert len(results) == BATCH_SIZE + 3

    @pytest.mark.parametrize("error", _config_errors(), ids=lambda e: type(e).__name__)
    async def test_config_or_account_error_raises_instead_of_fallback(self, error):
        """Retired model, bad params, bad key or no balance must fail the run, not degrade it."""
        client = _make_mock_client("")
        client.messages.create = AsyncMock(side_effect=error)
        classifier = LLMClassifier(client=client)
        items = [make_extracted_item(title="GPT-5 LLM achieves SOTA on MMLU benchmark")]
        with pytest.raises(type(error)):
            await classifier.classify(items)

    async def test_fallback_to_keyword_on_server_error(self):
        client = _make_mock_client("")
        client.messages.create = AsyncMock(
            side_effect=anthropic.InternalServerError(
                message="internal error",
                response=MagicMock(status_code=500),
                body=None,
            )
        )
        classifier = LLMClassifier(client=client)
        items = [
            make_extracted_item(
                title="GPT-5 LLM achieves SOTA on MMLU benchmark with transformer architecture",
                text="New model training fine-tuning attention weights parameters",
                score=100,
            ),
        ]
        results = await classifier.classify(items)
        # Should fall back to keyword classifier
        assert len(results) >= 1
        assert results[0].topic == "models"

    async def test_fallback_on_rate_limit_exhaustion(self):
        client = _make_mock_client("")
        exc = anthropic.RateLimitError(
            message="rate limited",
            response=MagicMock(status_code=429),
            body=None,
        )
        client.messages.create = AsyncMock(side_effect=exc)
        classifier = LLMClassifier(client=client)
        items = [
            make_extracted_item(
                title="GPT-5 LLM achieves SOTA on MMLU benchmark with transformer architecture",
                text="New model training fine-tuning attention weights parameters",
                score=100,
            ),
        ]
        results = await classifier.classify(items)
        # Should fall back to keyword classifier after retries exhausted
        assert len(results) >= 1

    async def test_classify_handles_invalid_idx(self):
        response = _make_llm_response(
            [
                {
                    "idx": 99,
                    "is_news": True,
                    "topic": "models",
                    "relevance": 0.9,
                    "summary": "Resumen",
                },
                {
                    "idx": -1,
                    "is_news": True,
                    "topic": "models",
                    "relevance": 0.9,
                    "summary": "Resumen",
                },
                {
                    "idx": 0,
                    "is_news": True,
                    "topic": "models",
                    "relevance": 0.9,
                    "summary": "Resumen valido",
                },
            ]
        )
        classifier, _ = self._make_classifier(response)
        items = [make_extracted_item(title="GPT-5", score=100)]
        results = await classifier.classify(items)
        assert len(results) == 1
        assert results[0].summary == "Resumen valido"

    async def test_classify_handles_malformed_llm_response(self):
        """Malformed (non-parseable) JSON must NOT be silently dropped as 0 results.

        It must raise LLMParseError internally, which activates the existing
        KeywordClassifier fallback for that batch (#5) -- not silently lose it.
        """
        client = _make_mock_client("This is not valid JSON at all!!!")
        classifier = LLMClassifier(client=client)
        items = [
            make_extracted_item(
                title="GPT-5 LLM achieves SOTA on MMLU benchmark with transformer architecture",
                text="New model training fine-tuning attention weights parameters",
                score=100,
            ),
        ]
        with patch("src.classifiers.llm.logger") as mock_logger:
            results = await classifier.classify(items)

        # Keyword fallback picks up the strong AI-keyword title -> not lost in silence.
        assert len(results) >= 1
        assert results[0].topic == "models"
        # A parse-failure-specific error log was emitted (distinct from the generic
        # "llm_batch_failed_using_fallback" warning already logged for other errors).
        error_events = [call.args[0] for call in mock_logger.error.call_args_list]
        assert "llm_response_not_parseable" in error_events

    async def test_classify_malformed_response_increments_parse_failure_metric(self):
        """A non-parseable LLM response increments the parse-failure metric (#5)."""
        from src.core.metrics import llm_parse_failures_total

        before = llm_parse_failures_total._value.get()
        client = _make_mock_client("This is not valid JSON at all!!!")
        classifier = LLMClassifier(client=client)
        items = [make_extracted_item(title="GPT-5 model release", score=100)]

        await classifier.classify(items)

        assert llm_parse_failures_total._value.get() == before + 1

    async def test_classify_legitimate_empty_array_does_not_fall_back(self):
        """A literal "[]" response is success (no news in the batch), not a failure."""
        client = _make_mock_client("[]")
        classifier = LLMClassifier(client=client)
        items = [make_extracted_item(title="GPT-5 model release", score=100)]

        with patch("src.classifiers.llm.logger") as mock_logger:
            results = await classifier.classify(items)

        assert results == []
        error_events = [call.args[0] for call in mock_logger.error.call_args_list]
        assert "llm_response_not_parseable" not in error_events

    async def test_classify_priority_calculation(self):
        response = _make_llm_response(
            [
                {
                    "idx": 0,
                    "is_news": True,
                    "topic": "models",
                    "relevance": 0.95,
                    "summary": "Resumen",
                },
            ]
        )
        classifier, _ = self._make_classifier(response)
        items = [make_extracted_item(title="GPT-5", score=600)]
        results = await classifier.classify(items)
        assert len(results) == 1
        # score 600 -> priority 1, relevance 0.95 -> -2, clamped to 1
        assert results[0].priority == 1

    async def test_classify_creates_client_from_settings(self):
        """When no client provided, creates one from settings."""
        settings = _make_settings()
        with patch("src.classifiers.llm.get_settings", return_value=settings):
            classifier = LLMClassifier()
            # We can't actually call classify without a real client,
            # but we can test that _get_client creates one
            mock_instance = MagicMock()
            with patch(
                "src.classifiers.llm.anthropic.AsyncAnthropic",
                return_value=mock_instance,
            ) as mock_cls:
                client = classifier._get_client()
                mock_cls.assert_called_once_with(
                    api_key="test-key",
                    max_retries=MAX_RETRIES,
                    timeout=REQUEST_TIMEOUT_SECONDS,
                )
                assert client is mock_instance


# ---------------------------------------------------------------------------
# Edge-case tests: _parse_llm_json
# ---------------------------------------------------------------------------
class TestParseLlmJsonEdgeCases:
    def test_truncated_json_raises_parse_error(self):
        """Truncated JSON (e.g. response cut off mid-array) is a parse failure."""
        with pytest.raises(LLMParseError):
            _parse_llm_json('[{"topic": "models"')

    def test_empty_string_raises_parse_error(self):
        """Empty response -- the LLM returned nothing -- is a parse failure."""
        with pytest.raises(LLMParseError):
            _parse_llm_json("")

    def test_whitespace_only_raises_parse_error(self):
        """Whitespace-only response is a parse failure, not a legitimate []."""
        with pytest.raises(LLMParseError):
            _parse_llm_json("\n\n")

    def test_text_without_array_raises_parse_error(self):
        """Prose with no JSON array anywhere in it is a parse failure."""
        with pytest.raises(LLMParseError):
            _parse_llm_json("I cannot classify these items right now.")

    def test_legitimate_empty_array_is_not_a_parse_error(self):
        """A literal "[]" is a valid, successful response (no items to classify)."""
        assert _parse_llm_json("[]") == []


# ---------------------------------------------------------------------------
# Edge-case tests: LLMClassifier
# ---------------------------------------------------------------------------
class TestLLMClassifierEdgeCases:
    @pytest.fixture(autouse=True)
    def _patch_settings(self):
        with (
            patch(
                "src.classifiers.llm.get_settings",
                return_value=_make_settings(),
            ),
            patch(
                "src.classifiers.keyword.get_settings",
                return_value=_make_settings(),
            ),
        ):
            yield

    async def test_batch_partial_failure(self):
        """First batch OK, second raises -> first batch results + fallback for second."""
        # Build a response for the first batch (BATCH_SIZE items, all classified)
        first_batch_response = _make_llm_response(
            [
                {
                    "idx": i,
                    "is_news": True,
                    "topic": "models",
                    "relevance": 0.9,
                    "summary": f"Resumen batch1 item {i}",
                }
                for i in range(BATCH_SIZE)
            ]
        )

        # Create enough items to trigger 2 batches
        items = [
            make_extracted_item(
                title=f"GPT model {i} LLM transformer SOTA MMLU benchmark architecture",
                text="New model training fine-tuning attention weights parameters",
                url=f"https://example.com/{i}",
                score=100,
            )
            for i in range(BATCH_SIZE + 2)
        ]

        client = _make_mock_client(first_batch_response)
        # First call succeeds, second raises
        client.messages.create = AsyncMock(
            side_effect=[
                _response(first_batch_response),
                anthropic.InternalServerError(
                    message="internal error",
                    response=MagicMock(status_code=500),
                    body=None,
                ),
            ]
        )

        classifier = LLMClassifier(client=client)
        results = await classifier.classify(items)

        assert client.messages.create.call_count == 2
        # First batch: BATCH_SIZE LLM results; second batch: 2 items via keyword fallback
        # Keyword fallback may or may not classify items depending on keyword matches
        # But we should have at least the BATCH_SIZE from the first batch
        assert len(results) >= BATCH_SIZE

    async def test_non_retryable_auth_error(self):
        """AuthenticationError is NOT retryable and NOT hidden by the fallback: 1 call, raises."""
        client = _make_mock_client("")
        client.messages.create = AsyncMock(
            side_effect=anthropic.AuthenticationError(
                message="invalid api key",
                response=MagicMock(status_code=401),
                body=None,
            )
        )
        classifier = LLMClassifier(client=client)
        items = [
            make_extracted_item(
                title="GPT-5 LLM achieves SOTA on MMLU benchmark with transformer architecture",
                text="New model training fine-tuning attention weights parameters",
                score=100,
            ),
        ]
        with pytest.raises(anthropic.AuthenticationError):
            await classifier.classify(items)
        assert client.messages.create.call_count == 1
