"""HuggingFace Trending models extractor."""

from __future__ import annotations

import html
import re
from datetime import UTC, datetime, timedelta

import httpx

from src.core.config import get_settings
from src.core.dates import parse_iso_z
from src.core.logging import get_logger
from src.core.metrics import extractor_duration_seconds
from src.extractors._common import record_extraction
from src.extractors.base import BaseExtractor, ExtractedItem

logger = get_logger(__name__)
API_URL = "https://huggingface.co/api/models"
DAILY_PAPERS_URL = "https://huggingface.co/api/daily_papers"
ARXIV_API_URL = "https://export.arxiv.org/api/query"


def _is_quantized_reupload(model: dict) -> bool:
    """Check if a model is a quantization/re-upload based on HF API metadata."""
    tags = model.get("tags", [])
    if any(tag.startswith("base_model:quantized:") for tag in tags):
        return True
    return model.get("library_name") is None


class HuggingFaceExtractor(BaseExtractor):
    """Extracts trending AI models from HuggingFace Hub API."""

    @staticmethod
    def _build_model_text(model_id: str, model: dict) -> str:
        """Build descriptive text from model metadata for the classifier."""
        parts = [model_id]
        pipeline_tag = model.get("pipeline_tag")
        if pipeline_tag:
            parts.append(f"Task: {pipeline_tag}")
        library = model.get("library_name")
        if library:
            parts.append(f"Library: {library}")
        return " | ".join(parts)

    @property
    def source_name(self) -> str:
        return "huggingface"

    async def _fetch_arxiv_abstracts(
        self, client: httpx.AsyncClient, paper_ids: list[str]
    ) -> dict[str, str]:
        """Batch fetch abstracts from arXiv API. Returns {paper_id: abstract}."""
        if not paper_ids:
            return {}
        try:
            resp = await client.get(
                ARXIV_API_URL,
                params={"id_list": ",".join(paper_ids), "max_results": len(paper_ids)},
            )
            resp.raise_for_status()
            # Parse XML: extract id and summary pairs
            entries = re.findall(
                r"<id>http://arxiv\.org/abs/([^<]+)</id>\s*.*?<summary>(.*?)</summary>",
                resp.text,
                re.DOTALL,
            )
            return {pid.split("v")[0]: abstract.strip() for pid, abstract in entries}
        except Exception as exc:
            logger.warning("arxiv_abstract_fetch_failed", error=str(exc))
            return {}

    async def _fetch_daily_papers(
        self, client: httpx.AsyncClient, seen_urls: set[str]
    ) -> tuple[list[ExtractedItem], Exception | None]:
        """Fetch curated daily papers from HuggingFace with arXiv abstracts.

        Returns the items parsed and the error that cut the fetch short, if any.
        """
        items: list[ExtractedItem] = []
        error: Exception | None = None
        try:
            resp = await client.get(DAILY_PAPERS_URL)
            resp.raise_for_status()
            papers = resp.json()

            # Collect paper IDs for batch abstract fetch
            new_papers: list[dict] = []
            for entry in papers:
                paper = entry.get("paper", {})
                paper_id = paper.get("id", "")
                if not paper_id:
                    continue
                url = f"https://arxiv.org/abs/{paper_id}"
                if url in seen_urls:
                    continue
                seen_urls.add(url)
                new_papers.append(paper)

            # Batch fetch abstracts from arXiv
            abstracts = await self._fetch_arxiv_abstracts(client, [p["id"] for p in new_papers])

            for paper in new_papers:
                paper_id = paper["id"]
                url = f"https://arxiv.org/abs/{paper_id}"

                authors = paper.get("authors", [])
                author = authors[0].get("name", "unknown") if authors else "unknown"

                published = parse_iso_z(paper.get("publishedAt", ""))

                title = html.unescape(paper.get("title", paper_id))
                abstract = abstracts.get(paper_id, "")
                text = f"{title}\n{abstract}" if abstract else title

                items.append(
                    ExtractedItem(
                        title=title,
                        source=self.source_name,
                        url=url,
                        text=text,
                        author=author,
                        published_at=published,
                        score=paper.get("upvotes", 0),
                        metadata={
                            "paper_id": paper_id,
                            "upvotes": paper.get("upvotes", 0),
                            "type": "daily_paper",
                            "has_abstract": bool(abstract),
                        },
                    )
                )
        except Exception as exc:
            error = exc
            logger.warning("huggingface_daily_papers_failed", error=str(exc))

        return items, error

    async def extract(self, since_hours: int = 48) -> list[ExtractedItem]:
        settings = get_settings()
        min_downloads = settings.hf_min_downloads
        max_items = settings.max_items_per_source
        since_cutoff = datetime.now(tz=UTC) - timedelta(hours=since_hours)

        seen_urls: set[str] = set()
        items: list[ExtractedItem] = []
        models_error: Exception | None = None

        with extractor_duration_seconds.labels(source=self.source_name).time():
            async with httpx.AsyncClient(
                timeout=30,
                headers={"User-Agent": "AI-News-Platform/1.0"},
            ) as client:
                try:
                    params = {
                        "sort": "trendingScore",
                        "direction": "-1",
                        "limit": 50,
                    }
                    resp = await client.get(API_URL, params=params)
                    resp.raise_for_status()
                    models = resp.json()

                    for model in models:
                        downloads = model.get("downloads", 0)
                        if downloads < min_downloads:
                            continue

                        if _is_quantized_reupload(model):
                            continue

                        model_id = model.get("modelId") or model.get("id", "")
                        url = f"https://huggingface.co/{model_id}"

                        if url in seen_urls:
                            continue
                        seen_urls.add(url)

                        last_mod = parse_iso_z(model.get("lastModified", ""))

                        if last_mod is not None and last_mod < since_cutoff:
                            continue

                        hf_created_at = parse_iso_z(model.get("createdAt", ""))

                        items.append(
                            ExtractedItem(
                                title=model_id,
                                source=self.source_name,
                                url=url,
                                text=self._build_model_text(model_id, model),
                                author=model.get(
                                    "author",
                                    model_id.split("/")[0] if "/" in model_id else "unknown",
                                ),
                                published_at=last_mod,
                                score=downloads,
                                source_created_at=hf_created_at,
                                metadata={
                                    "pipeline_tag": model.get("pipeline_tag"),
                                    "downloads": downloads,
                                    "likes": model.get("likes", 0),
                                    "tags": model.get("tags", []),
                                    "type": "model",
                                },
                            )
                        )
                except Exception as exc:
                    models_error = exc
                    logger.warning("huggingface_fetch_failed", error=str(exc))

                # Also fetch daily papers
                daily_items, papers_error = await self._fetch_daily_papers(client, seen_urls)
                items.extend(daily_items)

        # Raise on total failure so run_extraction counts it and feeds the circuit
        # breaker. One feed answering with no items is a legitimate empty run.
        if models_error and papers_error and not items:
            raise RuntimeError(
                f"HuggingFace models and daily papers both failed: {models_error!r}"
            ) from models_error

        items.sort(key=lambda x: x.score or 0, reverse=True)
        items = items[:max_items]

        record_extraction(logger, self.source_name, items)

        return items
