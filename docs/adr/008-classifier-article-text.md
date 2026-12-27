# ADR-008: Every keyword match goes to the LLM, with the article text

**Date**: 2026-12-27
**Status**: Accepted
**Track**: B (medium risk: changes what is stored and what the classifier reads)

## Context

- Items with 3 or more keyword matches skipped the LLM and were dropped, without a log, when their
  keyword relevance was under `MIN_RELEVANCE_SCORE` (#49).
- The LLM read 200 characters per item, and for Hacker News only the title, so summaries were
  generic (#12).

## Decision

- Zero keyword matches: rejected. One or more: LLM. There is no auto-accept.
- The keyword pre-filter and the prompt read the same 2,000 characters (`MAX_TEXT_CHARS`).
- `fetch_article_texts()` downloads the page each new HN story links to, with `safe_get` and
  readability, and stores it in `full_text` (up to 50,000 characters). Ask/Show HN bodies come from
  Algolia. A page that cannot be read is logged (`article_fetch_failed`) and the title is used.
- It runs after the seen filter. Stories the LLM rejects are not stored and come back on every poll,
  so results, failures included, are kept in a 256-entry in-process cache.
- The article goes in `ExtractedItem.article_text`, not in `text`: `CredibilityValidator` scores the
  tone of `text`, and with article text it dropped 7 of 141 real stories that pass today.
- The no-LLM fallback keeps its relevance cut and logs what it drops
  (`keyword_fallback_dropped_items`). Its score is not on the LLM's scale, and storing those items
  would leave them without a summary for good. Polled sources retry them; arXiv, read once a day,
  does not.

## Measurement

Same items, production prompt, `claude-haiku-5-5` at `low`, one run. Only items accepted in every arm
are compared. "Adds a fact" was labelled blind by another model (Claude Sonnet), not by a person.

| Items | Text | Figure not in the title | Adds a fact |
|---|---|---|---|
| arXiv (30) | 200 chars | 4 (13%) | 12 (40%) |
| arXiv (30) | 2,000 chars | 24 (80%) | 29 (97%) |
| HN (26) | title only (before) | 1 (4%) | 2 (8%) |
| HN (26) | article, 200 chars | 9 (35%) | 21 (81%) |
| HN (26) | article, 2,000 chars | 18 (69%) | 26 (100%) |

- 99 of the 100 new figures in the 2,000-character summaries appear literally in the source text.
- HN reached 26 comparable items, not 30: the `is_news` gate rejects most of the sample (#6).
- Acceptance barely moved: arXiv 51 to 55 of 140, HN 38 to 45 of 153.
- In a sample of 141 HN stories, 112 gave usable text. GitHub pages work well.
- Tokens per item: about 240 in / 170 out before, 640-780 in / 160-200 out now, so roughly
  $0.00016 per item. Rejected stories are classified again on each poll, as before.

**What would have invalidated it**: arXiv summaries with a figure staying under 30%.

## Known limits

- Readability sometimes picks the wrong block (seen on one BBC page: the related-links list).
- The 20 s timeout stops waiting for a page but cannot stop a readability thread already running.
- `full_text` is indexed, so HN stories now match searches on the article body. The effect on result
  order was not measured.
- Stories already stored keep the title as `full_text`. Backfill scripts do not download articles.

**Rollback**: revert the commit. There is no migration or new setting.
