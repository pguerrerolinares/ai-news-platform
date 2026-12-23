# ADR-007: LLM classifier and chat on Anthropic (Claude Haiku 5.5)

**Date**: 2026-12-23
**Status**: Accepted
**Track**: B (medium risk: changes which items the classifier accepts)

## Context

The Moonshot account ran out of balance in August, October and November 2026; the last two outages
left 176 failed runs. Paul decided to move the LLM to Anthropic.

Anthropic has no embedding model, so embeddings stay on OpenAI (`text-embedding-3-small`).

## Decision

- Classifier and RAG chat use the `anthropic` SDK with `claude-haiku-5-5` at `low` effort.
  Settings: `ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL`, `ANTHROPIC_EFFORT`. The `OPENAI_*` settings are
  removed; `EMBEDDING_*` is unchanged.
- Prompt, parser, batch size and `MIN_RELEVANCE_SCORE=0.8` are unchanged.
- The hand-written retry loop is gone: the SDK retries 429, 5xx, timeouts and connection errors.
- The fail-loud rule of ADR-003 still applies: 4xx errors (no credit included) and the monthly spend
  cap fail the run. A refusal or a truncated answer sends that batch to the keyword fallback and logs
  `llm_response_not_parseable`.

Price per 1M tokens (input/output): $0.10/$0.50, against $0.95/$4.00 for `kimi-k2.6`. One live call
with 3 synthetic items used 1,286 input and 712 output tokens, thinking included. Extrapolated to up
to ~280 batches/day, that is roughly $5-6/month against an estimated $20 before.

## Not measured

Haiku 5.5 was **not** benchmarked against `kimi-k2.6`, by Paul's decision. `MIN_RELEVANCE_SCORE` was
calibrated for Kimi. Baseline before the change: 266-363 new items per full week (2026-11-16 to
2026-12-20).

**What would invalidate this decision**: the weekly count of new items leaving that range by more
than half in either direction, or repeated `llm_response_not_parseable` errors with
`stop_reason=refusal` (security papers are the likely trigger).

## Consequences

- `ANTHROPIC_API_KEY` must exist in Coolify **before** deploying. Without it the classifier falls back
  to keywords and almost nothing is stored; `/admin` then shows `classifier_keyword_only`.
- Two LLM vendors remain: Anthropic (classifier, chat) and OpenAI (embeddings).
- Rollback: revert the commit and redeploy. Keep the `OPENAI_*` variables in Coolify until the change
  has proven itself.
