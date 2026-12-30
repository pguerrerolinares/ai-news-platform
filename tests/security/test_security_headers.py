"""Security tests for response security headers."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient, Response

pytestmark = [pytest.mark.security, pytest.mark.asyncio(loop_scope="session")]

_EXPECTED = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "X-XSS-Protection": "0",
}


def _assert_all_headers_once(resp: Response) -> None:
    for name, value in _EXPECTED.items():
        assert resp.headers.get_list(name) == [value]
    assert len(resp.headers.get_list("X-Correlation-ID")) == 1
    assert resp.headers["X-Correlation-ID"]


class TestSecurityHeaders:
    """Verify security headers are present on all API responses."""

    async def test_standard_security_headers_present(self, security_client: AsyncClient):
        """All standard security headers must be present on every response."""
        resp = await security_client.get("/health")
        assert resp.headers["X-Content-Type-Options"] == "nosniff"
        assert resp.headers["X-Frame-Options"] == "DENY"
        assert resp.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
        assert resp.headers["X-XSS-Protection"] == "0"
        assert "camera=()" in resp.headers["Permissions-Policy"]

    async def test_hsts_only_in_non_debug(self, security_client: AsyncClient):
        """HSTS header must NOT be present when DEBUG=true (test env)."""
        resp = await security_client.get("/health")
        # Test env runs with DEBUG=true, so HSTS should be absent
        assert "Strict-Transport-Security" not in resp.headers

    async def test_headers_on_error_responses(self, security_client: AsyncClient):
        """Security headers must be present even on 4xx/5xx responses."""
        resp = await security_client.get("/api/items")  # 403 — no auth
        assert resp.status_code == 403
        assert resp.headers["X-Content-Type-Options"] == "nosniff"
        assert resp.headers["X-Frame-Options"] == "DENY"

    async def test_headers_on_body_too_large(self, security_client: AsyncClient):
        """The 413 is written by a middleware, not by a route."""
        resp = await security_client.post("/api/auth/guest", content=b"A" * 1_048_577)
        assert resp.status_code == 413
        _assert_all_headers_once(resp)

    async def test_headers_on_cors_preflight(self, security_client: AsyncClient):
        """The preflight response is written by CORSMiddleware, not by a route."""
        resp = await security_client.options(
            "/api/items",
            headers={"Origin": "http://localhost", "Access-Control-Request-Method": "GET"},
        )
        assert "access-control-allow-methods" in resp.headers
        _assert_all_headers_once(resp)

    async def test_headers_on_unhandled_exception(
        self, security_client: AsyncClient, auth_headers: dict[str, str]
    ):
        """The 500 is written by Starlette outside every user middleware."""
        from src.api.app import app
        from src.core.database import get_session

        async def _broken_session() -> None:
            raise RuntimeError("synthetic failure")

        app.dependency_overrides[get_session] = _broken_session
        transport = ASGITransport(app=app, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            resp = await client.get("/api/items", headers=auth_headers)

        assert resp.status_code == 500
        assert resp.text == "Internal Server Error"
        _assert_all_headers_once(resp)
