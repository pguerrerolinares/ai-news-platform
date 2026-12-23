"""Tests for src.api.app -- FastAPI endpoints (health, metrics)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from src.api.app import app


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
@pytest.fixture()
async def api_client() -> AsyncClient:
    """Create an httpx AsyncClient wired to the FastAPI app."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        yield ac  # type: ignore[misc]


# ---------------------------------------------------------------------------
# /health endpoint
# ---------------------------------------------------------------------------
def _patch_engine(connect_error: Exception | None = None):
    """Replace the DB engine so /health needs no real database."""
    engine = MagicMock()
    engine.connect.return_value = AsyncMock()
    engine.connect.return_value.__aenter__.side_effect = connect_error
    engine.connect.return_value.__aexit__.return_value = False
    return patch("src.api.app.get_engine", return_value=engine)


class TestHealthEndpoint:
    """Verify /health returns expected responses."""

    async def test_healthy_when_db_ok(self, api_client: AsyncClient):
        with _patch_engine():
            resp = await api_client.get("/health")

        assert resp.status_code == 200
        assert resp.json() == {"status": "healthy", "database": "connected"}

    async def test_unhealthy_when_db_fails_without_leaking_detail(self, api_client: AsyncClient):
        """The 503 body must not echo the raw exception string (info leak)."""
        with _patch_engine(ConnectionError("could not connect to secret-host:5432")):
            resp = await api_client.get("/health")

        assert resp.status_code == 503
        assert resp.json() == {"status": "unhealthy", "database": "unavailable"}


# ---------------------------------------------------------------------------
# /metrics endpoint
# ---------------------------------------------------------------------------
class TestMetricsEndpoint:
    """Verify /metrics returns Prometheus output."""

    async def test_metrics_returns_200(self, api_client: AsyncClient):
        resp = await api_client.get("/metrics")
        assert resp.status_code == 200

    async def test_metrics_content_type(self, api_client: AsyncClient):
        resp = await api_client.get("/metrics")
        ct = resp.headers.get("content-type", "")
        assert "text/plain" in ct

    async def test_metrics_contains_prometheus_data(self, api_client: AsyncClient):
        resp = await api_client.get("/metrics")
        body = resp.text
        # Prometheus output should contain at least the app info metric
        assert "ainews" in body

    async def test_metrics_contains_help_lines(self, api_client: AsyncClient):
        resp = await api_client.get("/metrics")
        body = resp.text
        # Prometheus exposition format includes HELP and TYPE lines
        assert "# HELP" in body or "# TYPE" in body


# ---------------------------------------------------------------------------
# Correlation ID header
# ---------------------------------------------------------------------------
class TestCorrelationIdHeader:
    """Verify that responses include the X-Correlation-ID header."""

    async def test_correlation_id_present(self, api_client: AsyncClient):
        resp = await api_client.get("/metrics")
        assert "x-correlation-id" in resp.headers

    async def test_correlation_id_is_string(self, api_client: AsyncClient):
        resp = await api_client.get("/metrics")
        cid = resp.headers["x-correlation-id"]
        assert isinstance(cid, str)
        assert len(cid) > 0


# ---------------------------------------------------------------------------
# Production settings guard
# ---------------------------------------------------------------------------
class TestValidateProductionSettings:
    """_validate_production_settings hard-fails on insecure prod config."""

    @staticmethod
    def _settings(**overrides):
        from src.core.config import Settings

        defaults = {
            "debug": False,
            "jwt_secret": "x" * 64,
            "database_url": "postgresql+asyncpg://x:x@localhost/x",
        }
        defaults.update(overrides)
        return Settings(**defaults)

    def test_valid_secret_passes(self):
        from src.api.app import _validate_production_settings

        _validate_production_settings(self._settings(jwt_secret="x" * 64))  # no raise

    def test_default_secret_raises(self):
        from src.api.app import _validate_production_settings

        with pytest.raises(RuntimeError, match="JWT_SECRET"):
            _validate_production_settings(self._settings(jwt_secret="change-me-in-production"))

    def test_short_secret_raises(self):
        from src.api.app import _validate_production_settings

        with pytest.raises(RuntimeError, match="32"):
            _validate_production_settings(self._settings(jwt_secret="x" * 31))

    def test_debug_mode_does_not_raise(self):
        from src.api.app import _validate_production_settings

        # In debug, even a short/default secret doesn't block startup (local dev).
        _validate_production_settings(self._settings(debug=True, jwt_secret="short"))

    def test_debug_mode_warns_on_insecure_secret(self):
        import structlog

        from src.api.app import _validate_production_settings

        with structlog.testing.capture_logs() as logs:
            _validate_production_settings(self._settings(debug=True, jwt_secret="short"))

        assert any(log["event"] == "insecure_jwt_secret_in_debug_mode" for log in logs)

    def test_debug_mode_does_not_warn_on_valid_secret(self):
        import structlog

        from src.api.app import _validate_production_settings

        with structlog.testing.capture_logs() as logs:
            _validate_production_settings(self._settings(debug=True, jwt_secret="x" * 64))

        assert not any(log["event"] == "insecure_jwt_secret_in_debug_mode" for log in logs)
