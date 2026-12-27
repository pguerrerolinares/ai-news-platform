"""Keyword-based classifier (pure computation, no external dependencies).

Uses word-boundary regex matching against 7 topic keyword maps to assign
topic and relevance score. Acts as a fast fallback when the LLM classifier
is unavailable.
"""

from __future__ import annotations

import re
from typing import TypedDict

from src.classifiers.base import BaseClassifier, ClassifiedItem
from src.core.config import get_settings
from src.core.logging import get_logger
from src.extractors.base import ExtractedItem

logger = get_logger(__name__)

# Text read per item, here and in the LLM prompt: the pre-filter must not reject an item
# for lack of keywords the LLM would have seen.
MAX_TEXT_CHARS = 2000


# ---------------------------------------------------------------------------
# Topic definitions with keyword lists
# ---------------------------------------------------------------------------
class TopicDefinition(TypedDict):
    """Keywords that match a topic, and the description the LLM prompt shows."""

    keywords: list[str]
    description: str


TOPIC_DEFINITIONS: dict[str, TopicDefinition] = {
    "models": {
        "keywords": [
            "GPT",
            "LLM",
            "model",
            "foundation model",
            "benchmark",
            "MMLU",
            "training",
            "fine-tuning",
            "weights",
            "parameters",
            "transformer",
            "diffusion",
            "multimodal",
            "vision language",
            "Llama",
            "Mistral",
            "Gemini",
            "Claude",
            "Qwen",
            "DeepSeek",
            "SOTA",
            "perplexity",
            "architecture",
            "attention",
            "context window",
            "token",
        ],
        "description": "New models, architectures, benchmarks, training",
    },
    "tools": {
        "keywords": [
            "framework",
            "library",
            "SDK",
            "API",
            "platform",
            "tool",
            "LangChain",
            "LlamaIndex",
            "HuggingFace",
            "vLLM",
            "Ollama",
            "deployment",
            "inference",
            "serving",
            "MLOps",
            "vector database",
            "embedding",
            "RAG pipeline",
            "prompt engineering",
            "eval",
        ],
        "description": "Frameworks, libraries, platforms, developer tools",
    },
    "papers": {
        "keywords": [
            "paper",
            "research",
            "arxiv",
            "study",
            "findings",
            "novel",
            "approach",
            "method",
            "algorithm",
            "SOTA",
            "state-of-the-art",
            "NeurIPS",
            "ICML",
            "ICLR",
            "ACL",
            "EMNLP",
            "CVPR",
            "experiment",
            "ablation",
            "preprint",
        ],
        "description": "Academic papers, research, novel methods",
    },
    "products": {
        "keywords": [
            "launch",
            "release",
            "product",
            "feature",
            "update",
            "app",
            "ChatGPT",
            "Claude",
            "Gemini",
            "Copilot",
            "assistant",
            "pricing",
            "API",
            "beta",
            "GA",
            "general availability",
            "subscription",
            "enterprise",
            "consumer",
        ],
        "description": "Product launches, features, updates",
    },
    "open_source": {
        "keywords": [
            "open source",
            "open-source",
            "OSS",
            "GitHub",
            "weights",
            "MIT",
            "Apache",
            "license",
            "community",
            "Llama",
            "Mistral",
            "Qwen",
            "DeepSeek",
            "Falcon",
            "self-hosted",
            "local",
            "on-premise",
        ],
        "description": "Open source releases, open models, released code",
    },
    "agents": {
        "keywords": [
            "agent",
            "agentic",
            "MCP",
            "tool use",
            "function calling",
            "autonomous",
            "workflow",
            "orchestration",
            "multi-agent",
            "reasoning",
            "planning",
            "code generation",
            "computer use",
            "browser use",
            "automation",
            "chain of thought",
        ],
        "description": "AI agents, automation, MCP, workflows",
    },
    "regulation": {
        "keywords": [
            "regulation",
            "policy",
            "law",
            "ban",
            "safety",
            "alignment",
            "ethics",
            "bias",
            "EU",
            "AI Act",
            "executive order",
            "governance",
            "responsible",
            "risk",
            "compliance",
            "copyright",
            "deepfake",
            "misinformation",
        ],
        "description": "Regulation, ethics, safety, AI policy",
    },
}

# ---------------------------------------------------------------------------
# Priority thresholds based on engagement score
# ---------------------------------------------------------------------------
_SCORE_THRESHOLDS: list[tuple[int, int]] = [(500, 1), (200, 2), (50, 3), (10, 4)]


def _calculate_priority(item: ExtractedItem, relevance: float) -> int:
    """Calculate priority (1-5) from item engagement score, relevance, and source."""
    priority_score = 5
    for threshold, value in _SCORE_THRESHOLDS:
        if (item.score or 0) > threshold:
            priority_score = value
            break

    if relevance >= 0.95:
        priority_score -= 2
    elif relevance >= 0.9:
        priority_score -= 1
    elif relevance <= 0.75:
        priority_score += 1

    if item.source in ("rss", "arxiv"):
        priority_score -= 1

    return max(1, min(5, priority_score))


def classify_by_keywords(item: ExtractedItem) -> tuple[str | None, float, int]:
    """Classify a single item by keyword matching.

    Returns:
        Tuple of (topic, relevance_score, match_count) or (None, 0.0, 0) if no match.
    """
    text = f"{item.title} {(item.body or '')[:MAX_TEXT_CHARS]}".lower()
    match_counts = {
        topic: sum(
            re.search(rf"\b{re.escape(keyword.lower())}\b", text) is not None
            for keyword in data["keywords"]
        )
        for topic, data in TOPIC_DEFINITIONS.items()
    }

    best_topic = max(match_counts, key=lambda topic: match_counts[topic])
    match_count = match_counts[best_topic]
    relevance = min(match_count / len(TOPIC_DEFINITIONS[best_topic]["keywords"]) * 3, 1.0)
    if relevance < 0.1:
        return None, 0.0, 0
    return best_topic, relevance, match_count


class KeywordClassifier(BaseClassifier):
    """Keyword-based classifier using word-boundary regex matching.

    Pure computation, no external dependencies. Serves as fallback
    when the LLM classifier is unavailable.
    """

    async def classify(self, items: list[ExtractedItem]) -> list[ClassifiedItem]:
        """Classify items by keyword matching.

        Filters by min_relevance_score and enabled topics from settings.
        """
        settings = get_settings()
        min_relevance = settings.min_relevance_score
        enabled_topics = settings.topics_list

        results: list[ClassifiedItem] = []
        below_min_relevance = 0
        for item in items:
            topic, relevance, _match_count = classify_by_keywords(item)

            if topic is None or topic not in enabled_topics:
                continue
            # Few items reach the cut (5-7 keywords of one topic). It stays because this
            # relevance is not on the LLM's scale, and storing the item would keep it without a
            # summary for good. Dropped, the next poll retries it (not arXiv: daily feed).
            if relevance < min_relevance:
                below_min_relevance += 1
                continue

            results.append(
                ClassifiedItem(
                    item=item,
                    topic=topic,
                    relevance_score=relevance,
                    summary=None,
                    priority=_calculate_priority(item, relevance),
                )
            )

        if below_min_relevance:
            logger.warning(
                "keyword_fallback_dropped_items",
                below_min_relevance=below_min_relevance,
                kept=len(results),
            )
        return results
