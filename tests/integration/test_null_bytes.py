"""A null byte in a text parameter is a 422: PostgreSQL cannot store or compare it."""

from __future__ import annotations

import pytest

from src.api.app import app

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="session")]

_TEXT_FILTERS = {"source", "topic", "q"}


def _text_filter_cases() -> list[tuple[str, str]]:
    """Every (path, parameter) of the API that takes a text filter, from the OpenAPI schema."""
    return [
        (path.replace("{item_date}", "2026-12-01"), param["name"])
        for path, operations in app.openapi()["paths"].items()
        for param in operations.get("get", {}).get("parameters", [])
        if param["in"] == "query" and param["name"] in _TEXT_FILTERS
    ]


def test_cases_cover_the_known_routes():
    """The schema walk finds the routes; an empty list would skip the test below silently."""
    cases = _text_filter_cases()
    assert ("/api/items", "source") in cases
    assert ("/api/items/by-date/2026-12-01", "topic") in cases
    assert ("/api/search", "q") in cases


@pytest.mark.parametrize(("path", "name"), _text_filter_cases())
async def test_null_byte_in_query_returns_422(client, auth_headers, path, name):
    params = {"q": "agents", name: "a\x00b"}
    resp = await client.get(path, params=params, headers=auth_headers)
    assert resp.status_code == 422
    assert resp.json() == {
        "error": {"code": "VALIDATION_ERROR", "message": f"{name} must not contain null bytes"}
    }


@pytest.mark.parametrize("name", ["question", "topic"])
async def test_null_byte_in_chat_body_returns_422(client, auth_headers, name):
    body = {"question": "What is new?", name: "abc\x00"}
    resp = await client.post("/api/chat", json=body, headers=auth_headers)
    assert resp.status_code == 422
    assert resp.json() == {
        "error": {"code": "VALIDATION_ERROR", "message": f"{name} must not contain null bytes"}
    }
