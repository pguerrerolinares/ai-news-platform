"""Tests for src.extractors.article_text — linked-article text for HN stories."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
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


def _dated_page(head: str = "", body: str = _BODY):
    response = _page()
    html = f"<html><head>{head}</head><body><article><p>{body}</p></article></body></html>"
    return httpx.Response(200, headers=response.headers, request=response.request, text=html)


_META = '<meta property="article:published_time" content="{}">'
_JSON_LD = '<script type="application/ld+json">{{"datePublished": "{}"}}</script>'


@pytest.mark.parametrize(
    ("page", "expected"),
    [
        (_dated_page(_META.format("2023-03-14T07:00:00Z")), "2023-03-14T07:00:00+00:00"),
        (_dated_page(_META.format("2023-03-14")), "2023-03-14T00:00:00+00:00"),
        (_dated_page(_JSON_LD.format("2023-03-14T09:00:00+02:00")), "2023-03-14T07:00:00+00:00"),
        # OpenAI: only inside the escaped JSON of the page
        (
            _dated_page(
                r'<script>push("{\"publicationDateText\":\"March 14, 2023\"}")</script>'
                '<time datetime="2026-12-22">Dec 22, 2026</time>'  # a related article
            ),
            "2023-03-14T00:00:00+00:00",
        ),
        # Several dates: the latest, so that a doubt never makes a page look old
        (
            _dated_page(_META.format("2023-03-14") + _JSON_LD.format("2026-12-21")),
            "2026-12-21T00:00:00+00:00",
        ),
        # A page without readable text still has a date
        (_dated_page(_META.format("2023-03-14"), body="short"), "2023-03-14T00:00:00+00:00"),
    ],
)
async def test_page_date_goes_to_metadata_and_not_to_published_at(page, expected):
    submitted = datetime(2026, 12, 11, tzinfo=UTC)
    item = _item(published_at=submitted)
    with _patch_get(return_value=page):
        await fetch_article_texts([item])
    assert item.metadata["page_published_at"] == expected
    assert item.published_at == submitted


@pytest.mark.parametrize(
    "head",
    [
        "",
        _JSON_LD.format("[launch date]"),
        _META.format("1970-01-01T00:00:00Z"),  # CMS placeholders for "no date"
        _META.format("0001-01-01T00:00:00Z"),
        '<meta property="article:modified_time" content="2023-03-14">',
        '<time datetime="2023-03-14">Mar 14, 2023</time>',
    ],
)
async def test_page_without_a_reliable_date_is_logged_and_left_alone(head):
    item = _item()
    with (
        _patch_get(return_value=_dated_page(head)),
        patch.object(article_text, "logger") as logger,
    ):
        await fetch_article_texts([item])
    assert "page_published_at" not in item.metadata
    assert item.article_text is not None
    assert any(call.args == ("article_date_not_found",) for call in logger.info.call_args_list)


async def test_page_date_is_kept_for_the_next_poll():
    with _patch_get(return_value=_dated_page(_META.format("2023-03-14"))) as get:
        await fetch_article_texts([_item()])
        again = _item()
        await fetch_article_texts([again])
    assert get.await_count == 1
    assert again.metadata["page_published_at"] == "2023-03-14T00:00:00+00:00"


async def test_failure_reading_the_date_does_not_cost_the_text():
    item = _item()
    with (
        _patch_get(return_value=_page()),
        patch.object(article_text, "_publication_date", side_effect=RuntimeError("boom")),
    ):
        await fetch_article_texts([item])
    assert item.article_text is not None
    assert "page_published_at" not in item.metadata
