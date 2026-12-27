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
- Hacker News stories whose URL is on an official domain (`HN_AUTHORITATIVE_DOMAINS`, the list the
  leading lane uses, matched by exact host or subdomain) get the higher of two scores: with velocity,
  and without it like RSS and arXiv. The domain vouches for them, so few points at capture must not
  sink them, and many points can still raise them. The lane that stored the story does not matter.
- `huggingface.co`, `community.openai.com` and `chat.openai.com` (shared chats) are left out of that
  rule: anyone can publish there. In a sample of 400 items, 14 of the 29 leading-lane stories were
  Hugging Face links, mostly community uploads.
- `VELOCITY_THRESHOLD_REDDIT` follows Hacker News. Reddit is disabled, so there is nothing to measure.

### Amended the same day

The first version applied the rule only to rows with `metadata.lane == "leading"`, always without
velocity. In production the keyword lane had stored official stories with 11-70 points, and they sank:
"GPT-6.2 Cyber" (13 points) went from first in `/api/items/top` to out of the top 25. Always dropping
velocity would fix that one, but it lowers official stories with many points: "GPT-6.3 Astra" (390
points) would go from 0.936 to 0.904. Hence the higher of the two.

## Not measured

- Whether readers prefer the new order. The before/after lists are in the pull request.
- Seven of the 227 items were left out: their score is Hugging Face downloads, not Hacker News points
  (the upsert keeps the highest score per URL, whatever the source). At 100 points/hour those rows
  rank first, so they have to be cleaned before rescoring.

## Consequences

- A Hacker News story with 1 point from any other domain, or from those three, loses almost the whole
  velocity term. Its score is not refreshed, so it stays low even if it takes off later.
- The rule looks at the domain, not at the page. Pricing, help, status, documentation and customer
  story pages on those domains get it too; the classifier decides whether they are news. Over 30 days
  they were 11 of the 60 official stories. One reached the top 25, a model release in the DeepSeek
  changelog.
- Changing `HN_AUTHORITATIVE_DOMAINS` changes the scores too, so it needs a rescore of Hacker News.
- Official domains missing from the list, such as `claude.com`, get no help.
- An item stored again later (its title was edited) keeps its first `created_at` and the highest score,
  so the live rescore and the scripts overestimate its velocity. How often this happens is not measured.
- Sources without engagement (RSS, arXiv) use other weights and gain places in the ranking.
- Scores already stored do not change until `scripts/rescore_all.py --source hackernews` runs, and until then
  `/api/items/top` mixes both scales. The script scores each item as of its ingestion, so it can be
  repeated with the same result.

**What would invalidate this decision**: the p95 at capture over 30 days leaving the 50-200 range, or
the pipeline starting to refresh the score of stored items.
