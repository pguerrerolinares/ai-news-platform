"""RAG chat service — retrieve context and stream LLM answers."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncGenerator

import anthropic
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import get_settings
from src.core.logging import get_logger
from src.core.models import NewsItem
from src.rag.retriever import EmbeddingUnavailableError, Retriever

logger = get_logger(__name__)

_MAX_TOKENS = 8000

SYSTEM_PROMPT = (
    "You are an expert AI and technology news assistant. "
    "Respond based ONLY on the news provided as context. "
    "If there is no relevant information, say so clearly. "
    "Include sources (titles and URLs) in your response. "
    "Respond in English."
)


class ChatService:
    """Stream chat answers using RAG: retrieve context, then query LLM."""

    def __init__(
        self,
        retriever: Retriever | None = None,
        llm_client: anthropic.AsyncAnthropic | None = None,
    ) -> None:
        settings = get_settings()
        self._retriever = retriever or Retriever()
        if llm_client is not None:
            self._llm = llm_client
        else:
            self._llm = anthropic.AsyncAnthropic(api_key=settings.anthropic_api_key)
        self._model = settings.anthropic_model
        self._effort = settings.anthropic_effort

    @staticmethod
    def _generate_msg_id() -> str:
        """Generate a unique message ID: msg_<12 hex chars>."""
        return f"msg_{uuid.uuid4().hex[:12]}"

    @staticmethod
    def _sse_event(event_type: str, data: dict[str, object]) -> str:
        """Format a single SSE frame with event type and JSON data."""
        return f"event: {event_type}\ndata: {json.dumps(data)}\n\n"

    def _build_context(self, items: list[NewsItem]) -> str:
        """Format retrieved items as context for the LLM prompt."""
        if not items:
            return "No relevant news found in the database."

        lines: list[str] = []
        for i, item in enumerate(items, 1):
            parts = [f"[{i}] {item.title}"]
            if item.summary:
                parts.append(f"   Summary: {item.summary}")
            if item.url:
                parts.append(f"   URL: {item.url}")
            if item.source:
                parts.append(f"   Source: {item.source}")
            if item.topic:
                parts.append(f"   Topic: {item.topic}")
            if item.published_at:
                parts.append(f"   Date: {item.published_at.strftime('%Y-%m-%d')}")
            lines.append("\n".join(parts))

        return "\n\n".join(lines)

    @staticmethod
    def _build_sources(items: list[NewsItem]) -> list[dict[str, str | None]]:
        """Build source list for the final SSE event."""
        return [
            {
                "id": str(item.id),
                "title": item.title,
                "url": item.url,
                "topic": item.topic,
            }
            for item in items
        ]

    async def chat_stream(
        self,
        session: AsyncSession,
        question: str,
        *,
        topic: str | None = None,
        limit: int = 5,
    ) -> AsyncGenerator[str, None]:
        """Stream OpenAI-style SSE events: tokens, sources, done."""
        msg_id = self._generate_msg_id()

        if not question.strip():
            msg = "Question cannot be empty"
            yield self._sse_event(
                "error",
                {
                    "id": msg_id,
                    "error": {"code": "INVALID_INPUT", "message": msg},
                },
            )
            yield self._sse_event("done", {"id": msg_id})
            return

        # 1. Retrieve relevant context
        #
        # Decision (Paul): fail loud here too, not just in the REST routes. Silently
        # falling back to "No relevant news found" would let the LLM answer from its
        # own knowledge while claiming to have checked the corpus — the same silent
        # degradation finding 1 fixes for /api/search/semantic. Chat has its own
        # SSE error-event channel, so we surface it there instead of raising.
        try:
            items = await self._retriever.retrieve(
                session,
                question,
                limit=limit,
                topic=topic,
            )
        except EmbeddingUnavailableError:
            logger.error("chat_embed_failed", exc_info=True)
            yield self._sse_event(
                "error",
                {
                    "id": msg_id,
                    "error": {
                        "code": "EMBEDDING_UNAVAILABLE",
                        "message": (
                            "Semantic search unavailable: the question could not be embedded"
                        ),
                    },
                },
            )
            yield self._sse_event("done", {"id": msg_id})
            return

        context = self._build_context(items)

        # 2. Build user message with context
        user_message = f"Context (recent news):\n\n{context}\n\n" f"User question: {question}"

        # 3. Stream LLM response
        try:
            async with asyncio.timeout(30):
                async with self._llm.messages.stream(
                    model=self._model,
                    max_tokens=_MAX_TOKENS,
                    system=SYSTEM_PROMPT,
                    messages=[{"role": "user", "content": user_message}],
                    output_config={"effort": self._effort},
                ) as stream:
                    async for content in stream.text_stream:
                        yield self._sse_event(
                            "message",
                            {
                                "id": msg_id,
                                "type": "token",
                                "content": content,
                            },
                        )
                    final = await stream.get_final_message()
                if final.stop_reason != "end_turn":
                    raise RuntimeError(f"incomplete answer: stop_reason={final.stop_reason}")

        except TimeoutError:
            logger.error("chat_stream_timeout", question=question[:100])
            yield self._sse_event(
                "error",
                {
                    "id": msg_id,
                    "error": {
                        "code": "LLM_TIMEOUT",
                        "message": "AI response timed out",
                    },
                },
            )

        except Exception as exc:
            logger.error("chat_stream_error", error=str(exc))
            yield self._sse_event(
                "error",
                {
                    "id": msg_id,
                    "error": {
                        "code": "CHAT_ERROR",
                        "message": "Error generating response",
                    },
                },
            )

        # 4. Send sources
        sources = self._build_sources(items)
        yield self._sse_event(
            "message",
            {
                "id": msg_id,
                "type": "sources",
                "content": sources,
            },
        )

        # 5. Done
        yield self._sse_event("done", {"id": msg_id})
