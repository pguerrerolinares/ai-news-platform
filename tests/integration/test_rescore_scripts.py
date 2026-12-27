"""The rescore scripts must write what the pipeline computed at ingestion (#31, #32)."""

from __future__ import annotations

import importlib.util
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.classifiers.base import ClassifiedItem
from src.core.models import NewsItem
from src.extractors.base import ExtractedItem
from src.pipeline.composite_scorer import CompositeScorer
from src.pipeline.stages.store import store_classified_items
from tests.integration.conftest import seed_news_item

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="session")]

ROOT = Path(__file__).resolve().parents[2]
CAPTURED = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
REPO = {
    "source": "github_search",
    "topic": "tools",
    "relevance_score": 0.85,
    "score": 5000,
    "published_at": CAPTURED - timedelta(hours=2),  # last push
    "source_created_at": CAPTURED - timedelta(days=100),
    "created_at": CAPTURED,
}


def _load_script(name: str, session: AsyncSession, monkeypatch) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    @asynccontextmanager
    async def _session():
        yield session

    monkeypatch.setattr(module, "get_async_session", _session)
    return module


async def test_rescore_all_uses_repo_age_at_capture(db_session, monkeypatch):
    item = await seed_news_item(db_session, **REPO, composite_score=0.1)
    await _load_script("rescore_all", db_session, monkeypatch).rescore_all()
    await db_session.refresh(item)
    assert item.composite_score == pytest.approx(0.457, abs=0.001)


async def test_rescore_all_can_be_limited_to_one_source(db_session, monkeypatch):
    repo = await seed_news_item(db_session, **REPO, composite_score=0.1)
    story = await seed_news_item(db_session, source="hackernews", composite_score=0.1)
    script = _load_script("rescore_all", db_session, monkeypatch)
    assert await script.rescore_all(source="hackernews") == 1
    await db_session.refresh(repo)
    await db_session.refresh(story)
    assert repo.composite_score == pytest.approx(0.1)
    assert story.composite_score != pytest.approx(0.1)


@pytest.mark.parametrize("page_date", [None, "2023-03-14T00:00:00+00:00"])
@pytest.mark.parametrize("script", ["rescore_all", "rescore_composite"])
async def test_official_story_scores_the_same_in_the_pipeline_and_the_scripts(
    db_session, monkeypatch, script, page_date
):
    """The keyword lane stores no lane marker, so the URL has to be enough."""
    story = ClassifiedItem(
        item=ExtractedItem(
            title="Launch",
            source="hackernews",
            url="https://openai.com/index/launch",
            score=13,
            published_at=datetime.now(tz=UTC) - timedelta(minutes=5),
            metadata={"search_query": "GPT"}
            | ({"page_published_at": page_date} if page_date else {}),
        ),
        topic="models",
        relevance_score=0.9,
    )
    CompositeScorer().score_batch([story])
    await store_classified_items(db_session, [story])
    item = (await db_session.execute(select(NewsItem))).scalar_one()
    item.composite_score = None
    await db_session.flush()

    module = _load_script(script, db_session, monkeypatch)
    await (module.rescore_all if script == "rescore_all" else module.rescore)()
    await db_session.refresh(item)
    assert item.composite_score == pytest.approx(story.composite_score, abs=0.001)
    # 0.55 if only velocity counted; an old page loses the 0.30 of recency
    assert (item.composite_score > 0.7) is (page_date is None)


async def test_rescore_composite_fills_only_nulls(db_session, monkeypatch):
    missing = await seed_news_item(db_session, **REPO)
    scored = await seed_news_item(db_session, **REPO, composite_score=0.1)
    await _load_script("rescore_composite", db_session, monkeypatch).rescore()
    await db_session.refresh(missing)
    await db_session.refresh(scored)
    assert missing.composite_score == pytest.approx(0.457, abs=0.001)
    assert scored.composite_score == pytest.approx(0.1)


async def test_rescore_all_dry_run_accepts_null_scores(db_session, monkeypatch):
    item = await seed_news_item(db_session, **REPO)
    script = _load_script("rescore_all", db_session, monkeypatch)
    await script.rescore_all(dry_run=True, batch_size=1)
    await db_session.refresh(item)
    assert item.composite_score is None
