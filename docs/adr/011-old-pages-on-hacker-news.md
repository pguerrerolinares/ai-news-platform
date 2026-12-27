# ADR-011: Old pages submitted to Hacker News get no recency

**Date**: 2026-12-27
**Status**: Accepted
**Track**: B (medium risk: changes the ranking of `/api/items/top` and `/api/items/latest`)

## Context

A Hacker News story is dated by its submission. "GPT 4 Released" (`openai.com/index/gpt-4/`, a page
from March 2023) was submitted on 2026-12-11 with 1 point and ranked second over 30 days (#61).

## Decision

- `fetch_article_texts()` already downloads the page of each new story. It now also reads the date the
  page declares as its publication, without new requests: `article:published_time`, `datePublished` in
  JSON-LD, or OpenAI's own `publicationDateText`. With several, the latest: a doubt must not make a new
  page look old.
- `<time>` and visible dates are not read: on OpenAI pages they belong to related articles.
  `dateModified` is not read either: sites touch old pages (Anthropic's 2024 posts say late 2026).
- The date is stored in `metadata["page_published_at"]`. `published_at` stays the submission time, because
  velocity, the date filters, the order of the lists and story grouping (ADR-009) depend on it.
- `CompositeScorer` computes recency from the page date when the page was more than 14 days old at
  submission. That gives zero recency. Nothing else changes, and the item is not dropped.
- No date, no change: the story scores as before and `article_date_not_found` is logged
  (`article_fetch_failed` if the page could not be downloaded). Dates before 1995 count as no date: they
  are placeholders such as 1970-01-01.

## Measurement

Hacker News stories of 30 days (2026-11-26 to 2026-12-26), pages downloaded once from a workstation.

- Official domains: a date in 41 of 65 pages. By site: openai.com 18 of 19, www.anthropic.com 9 of 11,
  blog.google 9 of 9, mistral.ai 2 of 5, claude.com 1 of 3. None in help, docs, PDF or
  alignment.anthropic.com pages.
- The 41 dates were compared by hand with the submission and the page: none was wrong.
- Other domains: a date in 37 of 162.
- Pages older than 14 days at submission: 3 of the 78 with a date (16, 899 and 1,369 days). The next one
  was 9 days old.
- "GPT 4 Released" goes from 0.91 to 0.61 and from second to 324th. No other item leaves the top 25.

## Consequences

- Old pages without a readable date still count as new.
- The date is stored with the row and never updated: the upsert does not touch `metadata`. A story stored
  before this change, or whose page could not be read that time, has no page date and a rescore does not
  move it.
- If a story with a page date is stored again after a restart and its page cannot be read then, the upsert
  keeps the higher score, without the penalty. `/latest` and the next rescore apply it again.
- A page that declares only the dates of nested or related items would take the latest of those. None was
  seen in the sample.
- A page rewritten in place with its first date (a changelog, a model page) counts as old.
- `publicationDateText` is an internal field of OpenAI's site. If it disappears, those pages go back to
  counting as new, and `with_date` in `article_fetch_complete` drops.

**What would invalidate this decision**: a real launch found with zero recency because of its page date.

**Rollback**: revert the commit and rescore Hacker News. There is no migration or new setting.
