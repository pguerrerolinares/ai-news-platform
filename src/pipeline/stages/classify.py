"""Classification stage — two-phase keyword/LLM + event dedup + variant collapse."""

from __future__ import annotations

import functools

from src.classifiers.base import ClassifiedItem
from src.classifiers.event_dedup import deduplicate_events
from src.classifiers.keyword import KeywordClassifier, classify_by_keywords
from src.classifiers.llm import LLMClassifier
from src.core.config import get_settings
from src.core.logging import get_logger
from src.core.metrics import classification_duration_seconds, items_classified_total
from src.extractors.base import ExtractedItem
from src.feed.variant_collapse import collapse_variants

logger = get_logger(__name__)


@functools.cache
def _warn_no_llm_api_key() -> None:
    """Log once per process that items are classified keyword-only (#32).

    Without an API key, classification silently degrades to KeywordClassifier
    for every item; without this the operator has no signal at all.
    """
    logger.warning("classifier_no_llm_api_key_using_keyword_fallback")


async def run_classification(items: list[ExtractedItem]) -> list[ClassifiedItem]:
    """Classify items, deduplicate events, and collapse HF variants.

    Steps:
    1. Two-phase classification: 0 keyword matches → reject, the rest → LLM
    2. Event deduplication (fuzzy title matching)
    3. HuggingFace variant collapse
    """
    if not items:
        return []

    settings = get_settings()

    # 1. Two-phase classification.
    with classification_duration_seconds.time():
        # No keyword of any topic: rejected without spending an LLM call.
        candidates = [item for item in items if classify_by_keywords(item)[2] >= 1]

        classified: list[ClassifiedItem] = []
        if candidates:
            if settings.anthropic_api_key:
                classifier = LLMClassifier()
            else:
                _warn_no_llm_api_key()
                classifier = KeywordClassifier()
            classified = await classifier.classify(candidates)

    items_classified_total.inc(len(classified))
    logger.info(
        "classification_complete",
        count=len(classified),
        candidates=len(candidates),
        rejected_no_keywords=len(items) - len(candidates),
    )

    # 2. Event dedup (fuzzy title matching, no LLM needed).
    if len(classified) > 1:
        classified = deduplicate_events(classified)
        logger.info("event_dedup_complete", count=len(classified))

    # 3. Variant collapse.
    before = len(classified)
    classified = collapse_variants(classified)
    logger.info("variant_collapse_complete", before=before, after=len(classified))

    return classified
