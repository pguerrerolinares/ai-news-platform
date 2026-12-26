"""Tests for src.extractors.article_text — linked-article text for HN stories."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from src.extractors import article_text
from src.extractors.article_text import MAX_ARTICLE_CHARS, fetch_article_texts
from src.extractors.base import ExtractedItem

_BODY = "The new model has 397B parameters and 17B active. " * 20


@pytest.fixture(autouse=True)
def _empty_cache():
    article_text._cache.clear()
    yield
    article_text._cache.clear()


def _item(url: str | None = "https://example.com/post", source: str = "hackernews", **kwargs):
    return ExtractedItem(title="A story", text="A story", source=source, url=url, **kwargs)


def _page(body: str = _BODY, status: int = 200, content_type: str = "text/html; charset=utf-8"):
    return httpx.Response(
        status,
        headers={"content-type": content_type},
        request=httpx.Request("GET", "https://example.com/post"),
        text=f"<html><body><article><p>{body}</p></article></body></html>",
    )


def _patch_get(**kwargs):
    return patch("src.extractors.article_text.safe_get", AsyncMock(**kwargs))


async def test_fills_article_text_and_leaves_title_text_and_hash_alone():
    item = _item()
    before = item.content_hash
    with _patch_get(return_value=_page()):
        await fetch_article_texts([item])
    assert item.article_text is not None
    assert "397B parameters" in item.article_text
    assert item.text == "A story"
    assert item.content_hash == before


@pytest.mark.parametrize(
    "item",
    [
        _item(source="arxiv"),
        _item(source="rss"),
        _item(url=None),
        _item(url="https://news.ycombinator.com/item?id=1", article_text="Ask HN body"),
    ],
)
async def test_other_sources_and_self_posts_are_not_fetched(item):
    before = item.article_text
    with _patch_get(return_value=_page()) as get:
        await fetch_article_texts([item])
    get.assert_not_called()
    assert item.article_text == before


@pytest.mark.parametrize(
    "outcome",
    [
        {"side_effect": httpx.ConnectError("boom")},
        {"side_effect": ValueError("Blocked private/reserved IP")},
        {"side_effect": lambda *_a, **_k: asyncio.sleep(5)},
        {"return_value": _page(status=403)},
        {"return_value": _page(content_type="application/pdf")},
        {"return_value": _page(body="Enable JavaScript")},
    ],
)
async def test_unusable_article_keeps_the_item_and_logs(outcome):
    item = _item(article_text="Show HN description")
    with (
        _patch_get(**outcome),
        patch.object(article_text, "_TIMEOUT_SECONDS", 0.05),
        patch.object(article_text, "logger") as logger,
    ):
        await fetch_article_texts([item])
    assert item.article_text == "Show HN description"
    assert logger.warning.call_args.kwargs["url"] == item.url


async def test_malformed_url_does_not_break_the_run():
    bad = _item("http://[bad")
    await fetch_article_texts([bad])
    assert bad.article_text is None


async def test_client_has_the_settings_safe_get_needs_against_ssrf():
    with _patch_get(return_value=_page()) as get:
        await fetch_article_texts([_item()])
    client = get.call_args.args[0]
    assert client.follow_redirects is False
    assert client.trust_env is False


async def test_charset_declared_only_in_meta_is_honoured():
    body = "Новая языковая модель " * 20
    html = f'<html><head><meta charset="windows-1251"></head><body><p>{body}</p></body></html>'
    response = httpx.Response(
        200,
        headers={"content-type": "text/html"},
        content=html.encode("windows-1251"),
        request=httpx.Request("GET", "https://example.com/post"),
    )
    item = _item()
    with _patch_get(return_value=response):
        await fetch_article_texts([item])
    assert item.article_text is not None
    assert "Новая языковая модель" in item.article_text


async def test_same_url_is_fetched_once_across_runs_even_when_it_failed():
    """Items the LLM rejects are never stored, so they come back on every poll."""
    ok, bad = "https://example.com/ok", "https://example.com/bad"

    async def _get(_client, url, **_kwargs):
        if url == bad:
            raise httpx.ConnectError("boom")
        return _page()

    with _patch_get(side_effect=_get) as get:
        await fetch_article_texts([_item(ok), _item(bad)])
        again = [_item(ok), _item(bad)]
        await fetch_article_texts(again)
    assert get.await_count == 2
    assert again[0].article_text is not None
    assert again[1].article_text is None


async def test_cache_is_bounded():
    with _patch_get(return_value=_page()), patch.object(article_text, "_CACHE_SIZE", 2):
        await fetch_article_texts([_item(f"https://example.com/{n}") for n in range(5)])
    assert len(article_text._cache) == 2


async def test_text_is_storable_in_postgres():
    """No NUL (invalid in a text column) and capped (tsvector rejects > 1 MB)."""
    item = _item()
    response = _page()
    huge = "a\x00b " * MAX_ARTICLE_CHARS
    with (
        _patch_get(return_value=response),
        patch("src.extractors.article_text._readable_text", return_value=huge),
    ):
        await fetch_article_texts([item])
    assert item.article_text is not None
    assert "\x00" not in item.article_text
    assert len(item.article_text) <= MAX_ARTICLE_CHARS
