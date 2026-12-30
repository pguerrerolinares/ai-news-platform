"""Standardized error responses for the API."""

from __future__ import annotations

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse


class APIError(HTTPException):
    """HTTPException with an error code for standardized responses."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        self.code = code
        super().__init__(status_code=status_code, detail=message)


def check_null_byte(name: str, value: str | None) -> None:
    """Reject a text value with a null byte, which PostgreSQL does not accept, with a 422."""
    if value is not None and "\x00" in value:
        raise APIError(422, "VALIDATION_ERROR", f"{name} must not contain null bytes")


async def reject_null_bytes(request: Request) -> None:
    """App-wide dependency: apply ``check_null_byte`` to every query parameter."""
    for name, value in request.query_params.multi_items():
        check_null_byte(name, value)


async def api_error_handler(request: Request, exc: APIError) -> JSONResponse:
    """Handle APIError exceptions with standardized format."""
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": {"code": exc.code, "message": exc.detail}},
    )


async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
    """Handle generic HTTPExceptions with standardized format."""
    code_map = {
        400: "BAD_REQUEST",
        401: "UNAUTHORIZED",
        403: "FORBIDDEN",
        404: "NOT_FOUND",
        413: "BODY_TOO_LARGE",
        422: "VALIDATION_ERROR",
        429: "RATE_LIMITED",
    }
    code = code_map.get(exc.status_code, "INTERNAL_ERROR")
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": {"code": code, "message": str(exc.detail)}},
    )
