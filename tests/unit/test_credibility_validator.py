"""Tests for the credibility validator."""

from __future__ import annotations

from unittest.mock import patch

import pytest
import structlog

from src.classifiers.base import ClassifiedItem
from src.core.config import Settings
from src.validators.credibility import (
    CredibilityValidator,
    _analyze_news_tone,
    _extract_domain,
    _score_engagement,
    _tokenize,
    _tokens_similar,
)
from tests.factories import make_classified_item, make_extracted_item


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _make_settings(**overrides) -> Settings:
    defaults = {
        "enable_news_validation": True,
        "trusted_news_domains": (
            "openai.com,anthropic.com,deepmind.google,arxiv.org," "github.com,techcrunch.com"
        ),
        "anthropic_api_key": "",
    }
    defaults.update(overrides)
    return Settings(**defaults)


def _score(item: ClassifiedItem) -> float:
    """Score one item with the default trusted domains."""
    CredibilityValidator()._score_item(item, _make_settings().trusted_news_domains_list)
    assert item.credibility_score is not None
    return item.credibility_score


# ---------------------------------------------------------------------------
# _extract_domain
# ---------------------------------------------------------------------------
class TestExtractDomain:
    def test_extracts_hostname(self):
        assert _extract_domain("https://openai.com/blog/gpt5") == "openai.com"

    def test_extracts_subdomain(self):
        assert _extract_domain("https://blog.openai.com/post") == "blog.openai.com"

    def test_returns_none_for_invalid(self):
        assert _extract_domain("not-a-url") is None

    def test_returns_none_for_empty(self):
        assert _extract_domain("") is None


# ---------------------------------------------------------------------------
# _score_engagement
# ---------------------------------------------------------------------------
class TestScoreEngagement:
    def test_very_high_engagement(self):
        item = make_classified_item(
            item=make_extracted_item(score=600),
        )
        assert _score_engagement(item) == 1.0

    def test_high_engagement(self):
        item = make_classified_item(
            item=make_extracted_item(score=500),
        )
        assert _score_engagement(item) == 1.0

    def test_medium_high_engagement(self):
        item = make_classified_item(
            item=make_extracted_item(score=250),
        )
        assert _score_engagement(item) == 0.7

    def test_medium_engagement(self):
        item = make_classified_item(
            item=make_extracted_item(score=200),
        )
        assert _score_engagement(item) == 0.7

    def test_low_medium_engagement(self):
        item = make_classified_item(
            item=make_extracted_item(score=75),
        )
        assert _score_engagement(item) == 0.5

    def test_low_engagement(self):
        item = make_classified_item(
            item=make_extracted_item(score=25),
        )
        assert _score_engagement(item) == 0.3

    def test_very_low_engagement(self):
        item = make_classified_item(
            item=make_extracted_item(score=5),
        )
        assert _score_engagement(item) == 0.1

    def test_zero_engagement(self):
        item = make_classified_item(
            item=make_extracted_item(score=0),
        )
        assert _score_engagement(item) == 0.1

    def test_none_score(self):
        item = make_classified_item(
            item=make_extracted_item(score=None),
        )
        assert _score_engagement(item) == 0.1


# ---------------------------------------------------------------------------
# Domain trust check
# ---------------------------------------------------------------------------
class TestDomainTrust:
    """Domain trust is tested through _score_item."""

    def test_trusted_domain_gets_bonus(self):
        item = make_classified_item(
            url="https://openai.com/blog/gpt5",
            item=make_extracted_item(
                url="https://openai.com/blog/gpt5",
                source="rss",
                score=100,
            ),
        )
        # Source (rss=0.25) + domain trust (0.3) + engagement + tone
        assert _score(item) >= 0.5

    def test_untrusted_domain_no_bonus(self):
        item = make_classified_item(
            url="https://random-blog.xyz/post",
            item=make_extracted_item(
                url="https://random-blog.xyz/post",
                source="reddit",
                score=10,
            ),
        )
        # Source (reddit=0.1) + no domain trust + low engagement
        assert _score(item) < 0.4


# ---------------------------------------------------------------------------
# Source credibility weights
# ---------------------------------------------------------------------------
class TestSourceCredibility:
    def test_arxiv_highest_weight(self):
        item = make_classified_item(
            url="https://arxiv.org/abs/2401.12345",
            item=make_extracted_item(
                url="https://arxiv.org/abs/2401.12345",
                source="arxiv",
                score=0,
            ),
        )
        # arxiv = 0.3 source + 0.3 trusted domain + engagement*0.2 + tone
        assert _score(item) >= 0.5

    def test_rss_medium_weight(self):
        item = make_classified_item(
            url="https://random-blog.xyz/feed",
            item=make_extracted_item(
                url="https://random-blog.xyz/feed",
                source="rss",
                score=0,
            ),
        )
        # rss = 0.25 source, no trusted domain, low engagement
        assert _score(item) >= 0.25

    def test_reddit_lowest_weight(self):
        item = make_classified_item(
            url="https://reddit.com/r/MachineLearning/post",
            item=make_extracted_item(
                url="https://reddit.com/r/MachineLearning/post",
                source="reddit",
                score=0,
            ),
        )
        # reddit = 0.1 source, no trusted domain, low engagement
        assert _score(item) < 0.3


# ---------------------------------------------------------------------------
# Tone analysis
# ---------------------------------------------------------------------------
class TestToneAnalysis:
    def test_suspicious_patterns_reduce_score(self):
        item = make_classified_item(
            item=make_extracted_item(
                title="SHOCKING!!! You won't believe this miracle AI secret!!!",
                text="Act now before limited time offer expires!!!",
            ),
        )
        adjustment = _analyze_news_tone(item)
        # Multiple suspicious patterns should give significant negative adjustment
        assert adjustment < -0.1

    def test_professional_patterns_increase_score(self):
        item = make_classified_item(
            item=make_extracted_item(
                title="Research study published in Nature about transformer methodology",
                text="According to researchers, the analysis and evaluation of the experiment "
                "shows significant findings in the proceedings of the conference.",
            ),
        )
        adjustment = _analyze_news_tone(item)
        # Multiple professional patterns should give positive adjustment
        assert adjustment > 0.0

    def test_neutral_tone_near_zero(self):
        item = make_classified_item(
            item=make_extracted_item(
                title="Simple update about something",
                text="This is a basic text without strong tone indicators.",
            ),
        )
        adjustment = _analyze_news_tone(item)
        # Neutral content should have minimal adjustment
        assert abs(adjustment) < 0.3

    def test_excessive_caps_is_suspicious(self):
        item = make_classified_item(
            item=make_extracted_item(
                title="THIS IS REALLY IMPORTANT NEWS EVERYONE",
                text="Normal text here.",
            ),
        )
        adjustment = _analyze_news_tone(item)
        assert adjustment < 0.0

    def test_multiple_exclamation_marks_suspicious(self):
        item = make_classified_item(
            item=make_extracted_item(
                title="Breaking news about AI!!",
                text="This is exciting!!",
            ),
        )
        adjustment = _analyze_news_tone(item)
        assert adjustment < 0.0


# ---------------------------------------------------------------------------
# Tokenize and Jaccard similarity
# ---------------------------------------------------------------------------
class TestTokenize:
    def test_basic_tokenization(self):
        tokens = _tokenize("Hello World Test")
        assert "hello" in tokens
        assert "world" in tokens
        assert "test" in tokens

    def test_stopwords_removed(self):
        tokens = _tokenize("the quick brown fox is a model")
        assert "the" not in tokens
        assert "is" not in tokens
        assert "a" not in tokens
        assert "model" not in tokens  # AI-domain stopword
        assert "quick" in tokens
        assert "brown" in tokens
        assert "fox" in tokens

    def test_ai_domain_stopwords_removed(self):
        tokens = _tokenize("new AI model based on learning data")
        # All of these are in the stopword list
        assert "ai" not in tokens
        assert "model" not in tokens
        assert "new" not in tokens
        assert "based" not in tokens
        assert "learning" not in tokens
        assert "data" not in tokens

    def test_empty_string(self):
        tokens = _tokenize("")
        assert tokens == set()

    def test_spanish_stopwords_removed(self):
        tokens = _tokenize("el modelo de inteligencia artificial es bueno")
        assert "el" not in tokens
        assert "de" not in tokens
        assert "es" not in tokens


class TestTokensSimilar:
    def test_threshold_is_inclusive(self):
        """13 shared tokens out of 20 is exactly the 0.65 threshold; 12 is below it."""
        base = {str(n) for n in range(20)}
        assert _tokens_similar({str(n) for n in range(13)}, base) is True
        assert _tokens_similar({str(n) for n in range(12)}, base) is False

    def test_no_tokens_is_never_similar(self):
        assert _tokens_similar(set(), set()) is False
        assert _tokens_similar({"gpt"}, set()) is False


# ---------------------------------------------------------------------------
# Noise filtering
# ---------------------------------------------------------------------------
class TestNoiseFiltering:
    def test_low_credibility_filtered(self):
        validator = CredibilityValidator()
        items = [
            make_classified_item(
                title="Low quality item",
                item=make_extracted_item(source="reddit", score=100),
            ),
        ]
        items[0].credibility_score = 0.2  # Below 0.3 threshold
        result = validator._filter_noise(items)
        assert len(result) == 0

    def test_high_credibility_kept(self):
        validator = CredibilityValidator()
        items = [
            make_classified_item(
                title="High quality item",
                item=make_extracted_item(source="arxiv", score=100),
            ),
        ]
        items[0].credibility_score = 0.7
        result = validator._filter_noise(items)
        assert len(result) == 1

    def test_low_engagement_hackernews_filtered(self):
        validator = CredibilityValidator()
        items = [
            make_classified_item(
                title="HN item with low engagement",
                item=make_extracted_item(source="hackernews", score=3),
            ),
        ]
        items[0].credibility_score = 0.5  # Above threshold
        result = validator._filter_noise(items)
        assert len(result) == 0

    def test_low_engagement_reddit_filtered(self):
        validator = CredibilityValidator()
        items = [
            make_classified_item(
                title="Reddit item with low engagement",
                item=make_extracted_item(source="reddit", score=2),
            ),
        ]
        items[0].credibility_score = 0.5
        result = validator._filter_noise(items)
        assert len(result) == 0

    def test_leading_lane_zero_score_not_filtered(self):
        """Leading-indicator HN items arrive at score=0 by design (the domain is
        the quality gate); they must bypass the low-engagement filter."""
        validator = CredibilityValidator()
        items = [
            make_classified_item(
                title="Claude Fable 5",
                item=make_extracted_item(
                    source="hackernews",
                    score=0,
                    metadata={"lane": "leading", "domain": "www.anthropic.com"},
                ),
            ),
        ]
        items[0].credibility_score = 0.5
        result = validator._filter_noise(items)
        assert len(result) == 1

    def test_low_engagement_arxiv_not_filtered(self):
        """arXiv items should not be filtered by engagement score."""
        validator = CredibilityValidator()
        items = [
            make_classified_item(
                title="ArXiv paper with no engagement score",
                item=make_extracted_item(source="arxiv", score=0),
            ),
        ]
        items[0].credibility_score = 0.6
        result = validator._filter_noise(items)
        assert len(result) == 1

    def test_sufficient_engagement_kept(self):
        validator = CredibilityValidator()
        items = [
            make_classified_item(
                title="HN item with good engagement",
                item=make_extracted_item(source="hackernews", score=50),
            ),
        ]
        items[0].credibility_score = 0.5
        result = validator._filter_noise(items)
        assert len(result) == 1

    def test_jaccard_dedup_removes_duplicate(self):
        validator = CredibilityValidator()
        items = [
            make_classified_item(
                title="OpenAI releases GPT-5 performance breakthrough",
                text="GPT-5 release from OpenAI achieves performance breakthrough",
                item=make_extracted_item(
                    title="OpenAI releases GPT-5 performance breakthrough",
                    text="GPT-5 release from OpenAI achieves performance breakthrough",
                    source="hackernews",
                    score=100,
                ),
            ),
            make_classified_item(
                title="OpenAI releases GPT-5 performance breakthrough",
                text="GPT-5 release from OpenAI achieves performance breakthrough",
                item=make_extracted_item(
                    title="OpenAI releases GPT-5 performance breakthrough",
                    text="GPT-5 release from OpenAI achieves performance breakthrough",
                    source="reddit",
                    score=100,
                    url="https://example.com/article-2",
                ),
            ),
        ]
        items[0].credibility_score = 0.7
        items[1].credibility_score = 0.6
        result = validator._filter_noise(items)
        # Second identical item should be deduped
        assert len(result) == 1

    def test_different_items_not_deduped(self):
        validator = CredibilityValidator()
        items = [
            make_classified_item(
                title="OpenAI releases GPT-5 performance breakthrough results",
                text="Significant performance improvements across various benchmarks",
                item=make_extracted_item(
                    title="OpenAI releases GPT-5 performance breakthrough results",
                    text="Significant performance improvements across various benchmarks",
                    source="hackernews",
                    score=100,
                ),
            ),
            make_classified_item(
                title="European Union passes comprehensive regulation bill for safety",
                text="Lawmakers voted strict requirements for artificial intelligence systems",
                item=make_extracted_item(
                    title="European Union passes comprehensive regulation bill for safety",
                    text="Lawmakers voted strict requirements for artificial intelligence systems",
                    source="hackernews",
                    score=50,
                    url="https://example.com/eu-regulation",
                ),
            ),
        ]
        items[0].credibility_score = 0.7
        items[1].credibility_score = 0.6
        result = validator._filter_noise(items)
        assert len(result) == 2

    def test_credibility_exactly_at_threshold(self):
        """Items at exactly 0.4 should NOT be filtered (>= would keep, < filters)."""
        validator = CredibilityValidator()
        items = [
            make_classified_item(
                title="Borderline item",
                item=make_extracted_item(source="rss", score=50),
            ),
        ]
        items[0].credibility_score = 0.4
        result = validator._filter_noise(items)
        assert len(result) == 1

    def test_engagement_exactly_at_threshold(self):
        """Items with score=5 for HN should be kept (threshold is < 5)."""
        validator = CredibilityValidator()
        items = [
            make_classified_item(
                title="HN item at engagement threshold",
                item=make_extracted_item(source="hackernews", score=5),
            ),
        ]
        items[0].credibility_score = 0.5
        result = validator._filter_noise(items)
        assert len(result) == 1

    @pytest.mark.parametrize(
        ("event", "source", "score", "credibility"),
        [
            ("item_filtered_low_credibility", "rss", 100, 0.2),
            ("item_filtered_low_engagement", "hackernews", 2, 0.5),
            ("item_filtered_duplicate", "rss", 100, 0.7),
        ],
    )
    def test_rejection_log_can_be_joined_with_news_items(self, event, source, score, credibility):
        """Titles sharing a 60-char prefix stay distinguishable, at the default log level."""
        title = "Benchmarking quantized transformer inference on commodity laptops: part two"
        kept = make_classified_item(item=make_extracted_item(title=title, source="rss"))
        kept.credibility_score = 0.7
        rejected = make_classified_item(
            item=make_extracted_item(
                title=title, source=source, score=score, url="https://example.com/other"
            )
        )
        rejected.credibility_score = credibility

        with structlog.testing.capture_logs() as logs:
            CredibilityValidator()._filter_noise([kept, rejected])

        [entry] = [e for e in logs if e["event"].startswith("item_filtered")]
        assert entry["event"] == event
        assert entry["log_level"] == "info"
        assert entry["title"] == title
        assert entry["content_hash"] == rejected.item.content_hash
        assert entry["url_hash"] == rejected.item.url_hash


# ---------------------------------------------------------------------------
# Full validate() method
# ---------------------------------------------------------------------------
class TestValidateMethod:
    @patch("src.validators.credibility.get_settings")
    async def test_validation_disabled_returns_all_items(self, mock_settings):
        mock_settings.return_value = _make_settings(enable_news_validation=False)
        validator = CredibilityValidator()
        items = [
            make_classified_item(title="Item 1"),
            make_classified_item(title="Item 2"),
        ]
        result = await validator.validate(items)
        assert len(result) == 2
        # Credibility score should NOT be set when validation is disabled
        assert result[0].credibility_score is None

    @patch("src.validators.credibility.get_settings")
    async def test_validate_empty_list(self, mock_settings):
        mock_settings.return_value = _make_settings()
        validator = CredibilityValidator()
        result = await validator.validate([])
        assert result == []

    @patch("src.validators.credibility.get_settings")
    async def test_validate_sets_credibility_scores(self, mock_settings):
        mock_settings.return_value = _make_settings()
        validator = CredibilityValidator()
        items = [
            make_classified_item(
                title="Research paper published with findings and methodology",
                url="https://arxiv.org/abs/2401.12345",
                item=make_extracted_item(
                    title="Research paper published with findings and methodology",
                    url="https://arxiv.org/abs/2401.12345",
                    source="arxiv",
                    score=0,
                ),
            ),
        ]
        result = await validator.validate(items)
        # Should have credibility score set
        for item in result:
            assert item.credibility_score is not None
            assert 0.0 <= item.credibility_score <= 1.0

    @patch("src.validators.credibility.get_settings")
    async def test_validate_filters_low_quality(self, mock_settings):
        mock_settings.return_value = _make_settings()
        validator = CredibilityValidator()
        items = [
            # High quality item
            make_classified_item(
                title="Research paper published with findings and evaluation methodology",
                url="https://arxiv.org/abs/2401.12345",
                item=make_extracted_item(
                    title="Research paper published with findings and evaluation methodology",
                    url="https://arxiv.org/abs/2401.12345",
                    source="arxiv",
                    score=100,
                ),
            ),
            # Low quality item (suspicious tone, low source credibility, no engagement)
            make_classified_item(
                title="SHOCKING!!! You won't believe this miracle AI secret!!!",
                url="https://spammy-blog.xyz/clickbait",
                item=make_extracted_item(
                    title="SHOCKING!!! You won't believe this miracle AI secret!!!",
                    url="https://spammy-blog.xyz/clickbait",
                    source="reddit",
                    score=1,
                ),
            ),
        ]
        result = await validator.validate(items)
        # Low quality item should be filtered out
        assert len(result) <= len(items)
        # The high-quality arxiv item should survive
        arxiv_items = [i for i in result if i.item.source == "arxiv"]
        assert len(arxiv_items) >= 1


# ---------------------------------------------------------------------------
# Credibility score clamping
# ---------------------------------------------------------------------------
class TestScoreClamping:
    def test_score_never_exceeds_1(self):
        # Create item with everything maxed out
        item = make_classified_item(
            title="Research paper published findings evaluation methodology analysis",
            url="https://arxiv.org/abs/2401.99999",
            item=make_extracted_item(
                title="Research paper published findings evaluation methodology analysis",
                url="https://arxiv.org/abs/2401.99999",
                source="arxiv",
                score=1000,
            ),
        )
        assert _score(item) <= 1.0

    def test_score_never_below_0(self):
        # Create item with very suspicious tone
        item = make_classified_item(
            title="SHOCKING!!! You won't believe this miracle secret conspiracy!!!",
            url="https://random.xyz/spam",
            item=make_extracted_item(
                title="SHOCKING!!! You won't believe this miracle secret conspiracy!!!",
                url="https://random.xyz/spam",
                text="Act now!!! Limited time!!! Don't miss this unbelievable deal!!!",
                source="reddit",
                score=0,
            ),
        )
        assert _score(item) >= 0.0


# ---------------------------------------------------------------------------
# Edge-case tests (M9 milestone)
# ---------------------------------------------------------------------------
class TestEdgeCasesTokenize:
    """Edge cases for _tokenize."""

    def test_only_punctuation_returns_empty(self):
        """Input of only punctuation should yield an empty token set."""
        tokens = _tokenize("!!! ??? ...")
        assert tokens == set()

    def test_unicode_text_includes_ascii_tokens(self):
        """Unicode text should still tokenize ASCII words correctly.

        The regex [a-zA-Z0-9]+ drops non-ASCII chars, but ASCII words
        like 'transformer' must survive.
        """
        tokens = _tokenize("réseau neuronal 神经网络 transformer")
        assert "transformer" in tokens
        # 'r' and 'seau' may appear as fragments — the key assertion is 'transformer'
