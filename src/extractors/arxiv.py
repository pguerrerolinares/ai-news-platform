"""ArXiv extractor using RSS feeds.

Fetches new paper announcements from arXiv RSS feeds for configured
categories (e.g. cs.AI, cs.CL, cs.LG), filters by keyword relevance,
and deduplicates by arXiv paper ID.

RSS endpoint: https://rss.arxiv.org/rss/{category}
"""

from __future__ import annotations

import html
import re

import httpx

from src.core.config import get_settings
from src.core.logging import get_logger
from src.core.metrics import extractor_duration_seconds
from src.core.text_utils import extract_feed_author, strip_html
from src.extractors._common import (
    parse_feed,
    parse_feed_date,
    raise_if_all_failed,
    record_extraction,
)
from src.extractors.base import BaseExtractor, ExtractedItem

logger = get_logger(__name__)

RSS_BASE = "https://rss.arxiv.org/rss"


class ArxivExtractor(BaseExtractor):
    """Extracts AI-related papers from arXiv RSS feeds."""

    @property
    def source_name(self) -> str:
        return "arxiv"

    async def extract(self, since_hours: int = 24) -> list[ExtractedItem]:
        """Extract new papers from arXiv RSS feeds.

        3-stage filter:
        1. Only "new" announcements (not cross-listings or replacements)
        2. Keyword regex matching on title + description
        3. Deduplication by arXiv paper ID
        """
        settings = get_settings()
        categories = settings.arxiv_categories_list
        keywords = settings.arxiv_keywords_list
        max_items = settings.max_items_per_source

        keyword_pattern = self._build_keyword_regex(keywords)
        seen_ids: set[str] = set()
        items: list[ExtractedItem] = []
        errors: list[Exception] = []

        with extractor_duration_seconds.labels(source=self.source_name).time():
            async with httpx.AsyncClient(
                timeout=30,
                headers={"User-Agent": "AI-News-Platform/1.0"},
            ) as client:
                for category in categories:
                    try:
                        new_items = await self._fetch_category(
                            client, category, keyword_pattern, seen_ids
                        )
                        items.extend(new_items)
                    except Exception as exc:
                        errors.append(exc)
                        logger.warning(
                            "arxiv_fetch_failed",
                            category=category,
                            error=str(exc),
                        )

        raise_if_all_failed(errors, len(categories), "arXiv feeds")

        items = items[:max_items]

        record_extraction(logger, self.source_name, items, categories=len(categories))

        return items

    async def _fetch_category(
        self,
        client: httpx.AsyncClient,
        category: str,
        keyword_pattern: re.Pattern[str] | None,
        seen_ids: set[str],
    ) -> list[ExtractedItem]:
        """Fetch and parse a single arXiv RSS category feed."""
        url = f"{RSS_BASE}/{category}"
        resp = await client.get(url)
        resp.raise_for_status()

        feed = await parse_feed(resp.text)
        items: list[ExtractedItem] = []

        for entry in feed.entries:
            # Stage 1: Only new announcements
            if not self._is_new_announcement(entry):
                continue

            # Extract arXiv ID for dedup
            arxiv_id = self._extract_arxiv_id(entry)
            if not arxiv_id:
                continue

            # Stage 3: Dedup by arXiv ID
            if arxiv_id in seen_ids:
                continue
            seen_ids.add(arxiv_id)

            # Stage 2: Keyword filtering
            title = html.unescape(entry.get("title", ""))
            description = self._clean_description(entry.get("summary", ""))
            if keyword_pattern and not keyword_pattern.search(f"{title} {description}"):
                continue

            link = entry.get("link", "")
            pdf_url = link.replace("/abs/", "/pdf/") if "/abs/" in link else ""
            authors = self._extract_authors(entry)
            published = parse_feed_date(entry)

            items.append(
                ExtractedItem(
                    title=title,
                    source=self.source_name,
                    url=link,
                    text=description,
                    author=authors,
                    published_at=published,
                    score=0,
                    metadata={
                        "arxiv_id": arxiv_id,
                        "category": category,
                        "pdf_url": pdf_url,
                    },
                )
            )

        return items

    @staticmethod
    def _build_keyword_regex(keywords: list[str]) -> re.Pattern[str] | None:
        """Build a compiled regex OR-pattern from keyword list."""
        if not keywords:
            return None
        return re.compile("|".join(re.escape(kw) for kw in keywords), re.IGNORECASE)

    @staticmethod
    def _is_new_announcement(entry: dict) -> bool:
        """Check if an entry is a 'new' announcement (not replacement/cross-list)."""
        summary = (entry.get("summary", "") or "").lower()
        # arXiv RSS uses "Announce Type: new" in the description; some feeds omit the marker
        return "announce type: new" in summary or "announce type:" not in summary

    @staticmethod
    def _extract_arxiv_id(entry: dict) -> str | None:
        """Extract the arXiv paper ID from entry link or id field."""
        link = entry.get("link", "") or entry.get("id", "") or ""
        match = re.search(r"arxiv\.org/abs/([^\s?#]+)", link)
        if match:
            # Strip version suffix (e.g. v1, v2)
            return re.sub(r"v\d+$", "", match.group(1))
        return None

    @staticmethod
    def _clean_description(text: str) -> str:
        """Remove HTML tags and 'Announce Type:' lines from description."""
        # Remove Announce Type lines before stripping HTML
        text = re.sub(r"Announce Type:.*?\n?", "", text, flags=re.IGNORECASE)
        return strip_html(text)

    @staticmethod
    def _extract_authors(entry: dict) -> str:
        """Extract author names from entry."""
        author = extract_feed_author(entry)
        if author:
            return author
        # Fallback: try extracting from description (arXiv-specific)
        summary = entry.get("summary", "") or ""
        match = re.search(r"Authors?:\s*(.+?)(?:\n|<)", summary)
        if match:
            return match.group(1).strip()
        return "unknown"
