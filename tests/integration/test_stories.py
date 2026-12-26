"""Integration tests: /api/items/top and /api/briefings/{date} return stories (ADR-009)."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import pytest

from tests.integration.conftest import seed_embedding, seed_news_item

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="session")]

NOW = datetime.now(tz=UTC)


def _vector(axis: int, distance: float = 0.0) -> list[float]:
    """Unit vector at cosine *distance* from the base vector of *axis*."""
    vec = [0.0] * 512
    vec[2 * axis] = 1.0 - distance
    vec[2 * axis + 1] = math.sqrt(1.0 - vec[2 * axis] ** 2)
    return vec


async def _seed(session, title, *, rank, axis, distance=0.0, embedded=True, **kw):
    kw.setdefault("published_at", NOW)
    item = await seed_news_item(session, title=title, composite_score=rank, score=rank * 100, **kw)
    if embedded:
        await seed_embedding(session, item, _vector(axis, distance))
    return item


def _shape(stories):
    return [
        (s["title"], None if s["coverage"] is None else [c["title"] for c in s["coverage"]])
        for s in stories
    ]


async def _top(client, headers, **params):
    resp = await client.get("/api/items/top", params=params, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp


class TestTopStories:
    async def test_same_story_comes_once_across_topics_and_sources(
        self, client, db_session, auth_headers
    ):
        await _seed(db_session, "OpenAI halts experiment", rank=0.9, axis=0, topic="agents")
        await _seed(db_session, "Claude ships", rank=0.8, axis=1)
        await _seed(
            db_session,
            "OpenAI halts experiment after agents wed",
            rank=0.7,
            axis=0,
            distance=0.1,
            topic="regulation",
            source="rss",
        )

        resp = await _top(client, auth_headers)

        assert _shape(resp.json()) == [
            ("OpenAI halts experiment", ["OpenAI halts experiment after agents wed"]),
            ("Claude ships", []),
        ]
        assert resp.headers["X-Total-Count"] == "3"

    async def test_filter_narrows_leads_but_not_coverage(self, client, db_session, auth_headers):
        await _seed(db_session, "HN take", rank=0.9, axis=0, source="hackernews")
        await _seed(db_session, "RSS take", rank=0.5, axis=0, distance=0.1, source="rss")

        resp = await _top(client, auth_headers, source="rss")

        assert _shape(resp.json()) == [("RSS take", ["HN take"])]

    async def test_same_topic_weeks_apart_is_two_stories(self, client, db_session, auth_headers):
        await _seed(db_session, "New", rank=0.9, axis=0)
        await _seed(db_session, "Old", rank=0.8, axis=0, published_at=NOW - timedelta(days=14))

        resp = await _top(client, auth_headers, days=30)

        assert _shape(resp.json()) == [("New", []), ("Old", [])]

    async def test_items_join_by_matching_the_lead_not_each_other(
        self, client, db_session, auth_headers
    ):
        await _seed(db_session, "A", rank=0.9, axis=0)
        await _seed(db_session, "B", rank=0.8, axis=0, distance=0.25)
        await _seed(db_session, "C", rank=0.7, axis=0, distance=0.6)  # 0.09 from B, 0.6 from A

        assert _shape((await _top(client, auth_headers)).json()) == [("A", ["B"]), ("C", [])]

    async def test_item_without_embedding_is_kept_and_says_so(
        self, client, db_session, auth_headers
    ):
        await _seed(db_session, "Embedded", rank=0.9, axis=0)
        await _seed(db_session, "Pending", rank=0.8, axis=0, embedded=False)

        resp = await _top(client, auth_headers)

        assert _shape(resp.json()) == [("Embedded", []), ("Pending", None)]

    async def test_embedding_of_another_model_does_not_count(
        self, client, db_session, auth_headers
    ):
        await _seed(db_session, "Current model", rank=0.9, axis=0)
        item = await _seed(db_session, "Other model", rank=0.8, axis=0, embedded=False)
        await seed_embedding(db_session, item, _vector(0), model="other-model")

        assert _shape((await _top(client, auth_headers)).json()) == [
            ("Current model", []),
            ("Other model", None),
        ]

    async def test_repeats_do_not_eat_the_limit_and_pages_do_not_overlap(
        self, client, db_session, auth_headers
    ):
        for i in range(12):  # one story that fills the first pool on its own
            await _seed(db_session, f"Big {i}", rank=0.99 - i / 1000, axis=0, distance=0.01 * i)
        for i in range(1, 4):
            await _seed(db_session, f"Other {i}", rank=0.5 - i / 100, axis=i)

        first = (await _top(client, auth_headers, limit=2)).json()
        second = (await _top(client, auth_headers, limit=2, offset=2)).json()

        assert [s["title"] for s in first] == ["Big 0", "Other 1"]
        assert len(first[0]["coverage"]) == 11
        assert _shape(second) == [("Other 2", []), ("Other 3", [])]


class TestBriefingStories:
    async def test_items_are_stories(self, client, db_session, auth_headers):
        await _seed(db_session, "Lead", rank=0.9, axis=0)
        await _seed(db_session, "Repeat", rank=0.8, axis=0, distance=0.1)
        await _seed(db_session, "Pending", rank=0.7, axis=1, embedded=False)

        resp = await client.get(f"/api/briefings/{NOW.date()}", headers=auth_headers)

        assert _shape(resp.json()["items"]) == [("Lead", ["Repeat"]), ("Pending", None)]
        assert resp.headers["X-Total-Count"] == "3"

    async def test_absurd_offset_is_rejected(self, client, auth_headers):
        url = f"/api/briefings/{NOW.date()}?offset={10**18}"

        resp = await client.get(url, headers=auth_headers)

        assert resp.status_code == 422
