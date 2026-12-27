# ADR-010: Engagement velocity is measured at capture

**Date**: 2026-12-27
**Status**: Accepted
**Track**: B (medium risk: changes the ranking of `/api/items/top` and `/api/items/latest`)

## Context

`velocity_threshold_hackernews` was 0.15 points/hour and every Hacker News item reached the maximum
velocity (#50). The value came from a p95 over stored items using their age at read time. The score
is stored at ingestion and not refreshed as votes arrive, so that division shrinks towards zero as items age.
At capture, the slowest of 227 items over 30 days had 0.55 points/hour.

`FeedBuilder` had the same mismatch: it rescored with the age at read time. The low threshold hid it.

## Decision

- Velocity = stored score / age **at capture** (`created_at`), in the pipeline, in the live rescore
  (`CompositeScorer.score_newsitem`) and in the rescore scripts. Recency still uses the current time.
- `VELOCITY_THRESHOLD_HACKERNEWS=100` points/hour. Measured p95 at capture: 135, bootstrap 95% CI
  84-147 (220 items, 2026-11-26 to 2026-12-26). 100 is a round value inside that interval.
- The 1-hour age floor stays. It lowers the velocity of newly published items: with a
  1-minute floor the p95 goes from 135 to 164.
- Stories from the Hacker News leading lane (`metadata.lane == "leading"`) are scored like RSS and
  arXiv, without velocity. The lane catches them at 0-1 points because the domain is official, so
  their velocity at capture measures nothing.
- `huggingface.co` and `community.openai.com` are left out of that rule: anyone can publish there. In a sample of 400 items, 14 of
  the 29 leading-lane stories were Hugging Face links, mostly community uploads.
- `VELOCITY_THRESHOLD_REDDIT` follows Hacker News. Reddit is disabled, so there is nothing to measure.

## Not measured

- Whether readers prefer the new order. The before/after lists are in the pull request.
- Seven of the 227 items were left out: their score is Hugging Face downloads, not Hacker News points
  (the upsert keeps the highest score per URL, whatever the source). At 100 points/hour those rows
  rank first, so they have to be cleaned before rescoring.

## Consequences

- A Hacker News story with 1 point from any other domain, or from those two, loses almost the whole
  velocity term. Its score is not refreshed, so it stays low even if it takes off later.
- An official story that already had many points when the leading lane caught it gets nothing for them.
- If the keyword lane stores or wins the story first, there is no lane marker and velocity applies. That
  lane needs more than 10 points, so there is engagement to measure.
- An item stored again later (its title was edited) keeps its first `created_at` and the highest score,
  so the live rescore and the scripts overestimate its velocity. How often this happens is not measured.
- Sources without engagement (RSS, arXiv) use other weights and gain places in the ranking.
- Scores already stored do not change until `scripts/rescore_all.py --source hackernews` runs, and until then
  `/api/items/top` mixes both scales. The script scores each item as of its ingestion, so it can be
  repeated with the same result.

**What would invalidate this decision**: the p95 at capture over 30 days leaving the 50-200 range, or
the pipeline starting to refresh the score of stored items.
