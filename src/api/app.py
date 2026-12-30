"""FastAPI application entry point."""

from __future__ import annotations

import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import ClassVar

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from prometheus_client import generate_latest
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from sqlalchemy import text
from starlette.middleware.base import RequestResponseEndpoint
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from src.api.errors import (
    APIError,
    api_error_handler,
    http_exception_handler,
    reject_null_bytes,
)
from src.api.ratelimit import get_client_ip
from src.api.routes.admin import router as admin_router
from src.api.routes.auth import router as auth_router
from src.api.routes.briefings import router as briefings_router
from src.api.routes.chat import router as chat_router
from src.api.routes.items import router as items_router
from src.api.routes.search import router as search_router
from src.api.routes.sources import router as sources_router
from src.api.routes.stats import router as stats_router
from src.api.routes.topics import router as topics_router
from src.core.config import Settings, get_settings
from src.core.database import close_db, get_engine, init_db
from src.core.logging import correlation_id_var, get_logger, set_correlation_id, setup_logging
from src.core.metrics import api_request_duration_seconds, api_requests_total

logger = get_logger(__name__)


class SecurityHeadersMiddleware:
    """ASGI middleware that adds standard security headers to every response."""

    _HEADERS: ClassVar[list[tuple[bytes, bytes]]] = [
        (b"x-content-type-options", b"nosniff"),
        (b"x-frame-options", b"DENY"),
        (b"referrer-policy", b"strict-origin-when-cross-origin"),
        (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
        (b"x-xss-protection", b"0"),
    ]

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        is_debug = get_settings().debug

        async def _send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers.extend(self._HEADERS)
                if not is_debug:
                    headers.append(
                        (b"strict-transport-security", b"max-age=31536000; includeSubDomains")
                    )
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, _send_with_headers)


_MAX_BODY_SIZE = 1_048_576  # 1MB


class BodySizeLimitMiddleware:
    """ASGI middleware that rejects request bodies larger than _MAX_BODY_SIZE."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        # A declared Content-Length is rejected without reading the body
        headers = dict(scope.get("headers", []))
        content_length = headers.get(b"content-length")
        if content_length and int(content_length) > _MAX_BODY_SIZE:
            await self._reject(scope, receive, send)
            return

        # A chunked body declares no size, so count what arrives. It is read before calling the
        # app because a route that ignores its body would otherwise never reach the limit.
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] != "http.request":
                break  # client disconnected: the app gets that message
            body += message.get("body", b"")
            if len(body) > _MAX_BODY_SIZE:
                await self._reject(scope, receive, send)
                return
            if not message.get("more_body", False):
                message = {"type": "http.request", "body": bytes(body), "more_body": False}
                break

        first: Message | None = message

        async def _replay() -> Message:
            nonlocal first
            if first is None:
                return await receive()
            replayed, first = first, None
            return replayed

        await self.app(scope, _replay, send)

    @staticmethod
    async def _reject(scope: Scope, receive: Receive, send: Send) -> None:
        response = JSONResponse(
            status_code=413,
            content={"error": {"code": "BODY_TOO_LARGE", "message": "Request body too large"}},
        )
        await response(scope, receive, send)


async def _unhandled_exception_handler(request: Request, exc: Exception) -> ASGIApp:
    """Build the 500 for an unhandled exception, with the headers the middlewares cannot add.

    Starlette sends it from ServerErrorMiddleware, which always wraps every middleware
    registered on the app, so the response is wrapped here instead.
    """
    headers = {"X-Correlation-ID": correlation_id_var.get()}
    return SecurityHeadersMiddleware(PlainTextResponse("Internal Server Error", 500, headers))


def _validate_production_settings(settings: Settings) -> None:
    """Warn or fail fast on an insecure JWT_SECRET.

    In debug mode (local dev) an insecure secret only logs a warning, so
    local dev isn't blocked. Outside debug mode it aborts startup.

    Raises:
        RuntimeError: if not in debug mode and JWT_SECRET is the default or too short.
    """
    insecure_default = settings.jwt_secret == "change-me-in-production"  # nosec B105
    too_short = len(settings.jwt_secret) < 32

    if settings.debug:
        if insecure_default or too_short:
            logger.warning(
                "insecure_jwt_secret_in_debug_mode",
                insecure_default=insecure_default,
                too_short=too_short,
            )
        return

    if insecure_default:
        raise RuntimeError("JWT_SECRET must be set in production (DEBUG=false)")
    if too_short:
        raise RuntimeError("JWT_SECRET must be at least 32 characters in production")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Application lifespan: setup and teardown."""
    setup_logging()

    # Block startup with insecure defaults in production
    _validate_production_settings(get_settings())

    logger.info("starting_application")
    await init_db()

    # Start scheduler if enabled (deferred import avoids circular dependency
    # and import-time side effects from APScheduler).
    # The API-only Docker image does not include apscheduler, so handle
    # ImportError gracefully — the API runs without the scheduler.
    scheduler = None
    try:
        from src.pipeline.scheduler import create_scheduler

        scheduler = create_scheduler()
        if scheduler is not None:
            scheduler.start()
            logger.info("scheduler_started")
    except ImportError:
        logger.info("scheduler_not_available", reason="apscheduler not installed")

    yield

    # Shutdown scheduler
    if scheduler is not None:
        scheduler.shutdown(wait=False)
        logger.info("scheduler_stopped")

    logger.info("shutting_down_application")
    await close_db()


settings = get_settings()

app = FastAPI(
    title="AI News Platform",
    description="AI News aggregation, classification, and search API",
    version="0.1.0",
    lifespan=lifespan,
    dependencies=[Depends(reject_null_bytes)],
    docs_url="/api/docs" if settings.debug else None,
    redoc_url=None,
)

app.add_middleware(BodySizeLimitMiddleware)

# CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
    expose_headers=["X-Total-Count", "X-Correlation-ID"],
)

# Rate limiting
limiter = Limiter(key_func=get_client_ip)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
app.add_exception_handler(APIError, api_error_handler)  # type: ignore[arg-type]
app.add_exception_handler(HTTPException, http_exception_handler)  # type: ignore[arg-type]
app.add_exception_handler(Exception, _unhandled_exception_handler)  # type: ignore[arg-type]

# Register route modules
app.include_router(auth_router)
app.include_router(items_router)
app.include_router(briefings_router)
app.include_router(search_router)
app.include_router(chat_router)
app.include_router(topics_router)
app.include_router(sources_router)
app.include_router(stats_router)
app.include_router(admin_router)


_UNLOGGED_PATHS = frozenset({"/health", "/metrics"})


@app.middleware("http")
async def metrics_middleware(request: Request, call_next: RequestResponseEndpoint) -> Response:
    """Track request metrics, add correlation ID and log the request with the client IP."""
    cid = set_correlation_id()
    start = time.monotonic()

    response = await call_next(request)

    duration = time.monotonic() - start
    endpoint = request.url.path
    method = request.method

    api_requests_total.labels(method=method, endpoint=endpoint, status=response.status_code).inc()
    api_request_duration_seconds.labels(method=method, endpoint=endpoint).observe(duration)

    if endpoint not in _UNLOGGED_PATHS:
        logger.info(
            "api_request",
            method=method,
            path=endpoint,
            status=response.status_code,
            duration_ms=round(duration * 1000, 1),
            client_ip=get_client_ip(request),
        )

    response.headers["X-Correlation-ID"] = cid
    return response


# Added last: the last middleware added is the outermost, so it also covers the responses
# that BodySizeLimitMiddleware (413) and CORSMiddleware (preflight) write themselves.
app.add_middleware(SecurityHeadersMiddleware)


@app.get("/health")
async def health_check() -> JSONResponse:
    """Health check endpoint. Verifies DB connectivity."""
    engine = get_engine()
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return JSONResponse(content={"status": "healthy", "database": "connected"})
    except Exception as exc:
        # Detail is logged server-side only; the response stays generic so the
        # 503 body can't leak DB hostnames/drivers to anonymous callers.
        logger.error("health_check_failed", error=str(exc))
        return JSONResponse(
            status_code=503,
            content={"status": "unhealthy", "database": "unavailable"},
        )


@app.get("/metrics")
async def metrics() -> Response:
    """Prometheus metrics endpoint."""
    return Response(
        content=generate_latest(),
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )
