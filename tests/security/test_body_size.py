"""Security tests for request body size limits."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from httpx import AsyncClient
from starlette.types import Message, Receive, Scope, Send

from src.api.app import BodySizeLimitMiddleware

pytestmark = [pytest.mark.security, pytest.mark.asyncio(loop_scope="session")]

_MAX_BODY = 1_048_576  # 1MB


async def _chunked(size: int) -> AsyncIterator[bytes]:
    """Yield `size` bytes in pieces; httpx sends an iterator as Transfer-Encoding: chunked."""
    while size > 0:
        piece = min(size, 65_536)
        yield b"A" * piece
        size -= piece


class TestBodySizeLimit:
    """Verify oversized request bodies are rejected."""

    async def test_oversized_body_rejected(self, security_client: AsyncClient):
        """Body > 1MB must be rejected with 413."""
        oversized = b"A" * (_MAX_BODY + 1)
        resp = await security_client.post(
            "/api/auth/guest",
            content=oversized,
            headers={"Content-Type": "application/octet-stream"},
        )
        assert resp.status_code == 413

    async def test_normal_body_accepted(self, security_client: AsyncClient):
        """Normal-sized body on guest endpoint must be accepted."""
        resp = await security_client.post("/api/auth/guest")
        # Should get 200 (guest token) — not 413
        assert resp.status_code == 200

    async def test_boundary_body_accepted(self, security_client: AsyncClient):
        """Body exactly at 1MB limit must be accepted."""
        # Create a body that's exactly 1MB
        padding = b"A" * (_MAX_BODY - 20)  # leave room for overhead
        resp = await security_client.post(
            "/api/auth/guest",
            content=padding,
            headers={"Content-Type": "application/octet-stream"},
        )
        # Should be 200 (ignores body), not 413
        assert resp.status_code == 200

    @pytest.mark.parametrize("path", ["/api/auth/guest", "/api/chat"])
    async def test_oversized_chunked_body_rejected(self, security_client: AsyncClient, path: str):
        """Without Content-Length the received bytes count, whether or not the route reads them."""
        resp = await security_client.post(path, content=_chunked(_MAX_BODY + 1))
        assert resp.status_code == 413
        assert resp.json()["error"]["code"] == "BODY_TOO_LARGE"

    async def test_chunked_body_at_limit_accepted(self, security_client: AsyncClient):
        """A chunked body of exactly 1MB is within the limit."""
        resp = await security_client.post("/api/auth/guest", content=_chunked(_MAX_BODY))
        assert resp.status_code == 200

    async def test_chunked_body_reaches_the_route_whole(
        self, security_client: AsyncClient, auth_headers: dict[str, str], monkeypatch
    ):
        """The route gets every piece of a body that arrives in several messages."""
        questions: list[str] = []

        class _FakeChat:
            async def chat_stream(self, session, question, **_kwargs) -> AsyncIterator[str]:
                questions.append(question)
                yield "data: ok\n\n"

        monkeypatch.setattr("src.api.routes.chat._get_chat_service", _FakeChat)

        async def pieces() -> AsyncIterator[bytes]:
            for piece in (b'{"question": "what ', b"is ", b'new?"}'):
                yield piece

        resp = await security_client.post(
            "/api/chat",
            content=pieces(),
            headers={**auth_headers, "Content-Type": "application/json"},
        )
        assert resp.status_code == 200
        assert resp.text == "data: ok\n\n"
        assert questions == ["what is new?"]

    async def test_disconnect_mid_body_reaches_the_app(self):
        """A client that leaves mid-body must not keep the middleware reading forever."""
        incoming: list[Message] = [
            {"type": "http.request", "body": b"abc", "more_body": True},
            {"type": "http.disconnect"},
        ]
        seen: list[Message] = []

        async def receive() -> Message:
            return incoming.pop(0)  # IndexError if read past the disconnect

        async def send(message: Message) -> None:
            raise AssertionError(message)

        async def inner(scope: Scope, receive: Receive, send: Send) -> None:
            seen.append(await receive())

        await BodySizeLimitMiddleware(inner)({"type": "http", "headers": []}, receive, send)
        assert seen == [{"type": "http.disconnect"}]
