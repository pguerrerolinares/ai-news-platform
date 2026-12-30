# AGENTS.md — AI News Platform

> **Last updated**: 2026-12-23 | **Status**: Production (pguerrero.me/ai-news)

## Project Overview

**AI News Platform** is a web-based AI news aggregation, classification, and search platform. It extracts news from multiple sources (HackerNews keyword + leading, arXiv, RSS, GitHub Trending, GitHub Search, HuggingFace, WebScraper; Reddit present but disabled by default), classifies them with keywords + an LLM (Claude Haiku 5.5), stores in PostgreSQL with pgvector embeddings, and serves via a FastAPI REST API + React frontend. Includes RAG-based Q&A chat (currently inaccessible from the web — see Auth below).

**Evolved from**: `x-news-summarizer` (Telegram-only pipeline). This project adds a web UI, database, full-text search, RAG chat, and MCP integration.

**Key facts**:
- **Audience**: Public, guest-only (guest tokens, read-only access). No registered users, no login.
- **Development**: 100% by AI agents. Zero human coding.
- **Infrastructure**: Hetzner VPS (4GB RAM, ~5 EUR/month)
- **LLM**: Anthropic API, Claude Haiku 5.5 (classifier + RAG chat, ADR-007). Embeddings stay on OpenAI
- **Embeddings**: 512 dimensions (text-embedding-3-small, native)

## Architecture

```mermaid
flowchart LR
    Traefik["Traefik (Coolify: TLS + routing)"]
    subgraph Compose["docker-compose.coolify.yml on Hetzner VPS"]
        Frontend["frontend (nginx: React build + /api proxy)"]
        MCP["mcp (streamable-http)"]
        FastAPI["api (FastAPI)"]
        Pipeline["pipeline-cron (APScheduler)"]
        DB[("db: PostgreSQL 16 + pgvector")]
    end
    Traefik -->|/ai-news| Frontend --> FastAPI
    Traefik -->|/ai-news/mcp| MCP --> FastAPI
    FastAPI --> DB
    Pipeline --> DB
```

### Data Flow

```mermaid
flowchart TD
    Sources["Sources"] --> Extract["Extract (+ quant filter on HF, + arXiv abstracts on daily papers)"]
    Extract --> Dedup["Dedup"]
    Dedup --> SeenFilter["Seen Filter (DB: url_hash + title similarity)"]
    SeenFilter --> PreValidate["Pre-validation"]
    PreValidate --> Articles["Fetch linked articles (HN)"]
    Articles --> Classify["Two-Phase Classify (no keywords → reject, rest → LLM)"]
    Classify --> EventDedup["Event Dedup (fuzzy title matching)"]
    EventDedup --> VariantCollapse["Variant Collapse"]
    VariantCollapse --> Score["Composite Score"]
    Score --> Validate["Credibility"]
    Validate --> Store["Store (url_hash upsert with GREATEST)"]
    Store --> Briefing["Daily Briefing"]
    Briefing --> Embed["Embed (512-dim)"]
    Embed --> SaveStats["Save PipelineRun stats"]
    SaveStats --> API["FastAPI API"]
    API <--> UI["React UI"]
    API --> Chat["RAG Chat (SSE)"]

    subgraph Feed["Feed Pipeline (query-time)"]
        TimeWindow["Time-window filter (48h→72h→168h expansion)"] --> Rescore["Live rescore (CompositeScorer.score_newsitem)"]
        Rescore --> FeedCollapse["Variant Collapse"]
        FeedCollapse --> MMR["MMR Diversification"]
        MMR --> Paginate["Paginate"]
    end
```

## How to Run

### Development
```bash
# Setup
git clone <repo> && cd ai-news-platform
cp .env.example .env  # Fill in secrets (JWT_SECRET: 32+ characters)
python -m venv .venv && source .venv/bin/activate
pip install -e ".[api,pipeline,dev]"
git config core.hooksPath .githooks

# Database (requires Docker for PostgreSQL)
docker compose up db -d
set -a && source .env && set +a  # Alembic does not read .env
alembic upgrade head

# Run API
uvicorn src.api.app:app --reload --port 8000

# Run tests
pytest tests/ -v
```

### Frontend
```bash
cd frontend && bun install && bun run dev   # see frontend/README.md
```

### Production
Coolify deploys `docker-compose.coolify.yml` on every push to main that passes CI (see CI/CD Pipeline and
`docs/runbooks/deployment.md`). `docker-compose.yml` is the standalone stack; only its `db` service works today
(https://github.com/pguerrerolinares/ai-news-platform/issues/42).

### Pipeline (manual run)
```bash
python -m src.main
```

## File Map

```
ai-news-platform/
├── AGENTS.md / CLAUDE.md            # Agent guide / coding conventions
├── pyproject.toml                    # Dependencies + tool config
├── Dockerfile.{api,mcp,pipeline} / docker-compose.coolify.yml  # pipeline-cron HEALTHCHECK -> scripts/pipeline_healthcheck.py (see src/pipeline/health.py)
├── alembic/                          # DB migrations (19 versions)
├── src/
│   ├── main.py                       # CLI entry point
│   ├── core/
│   │   ├── config.py                 # Pydantic Settings (all env vars)
│   │   ├── database.py               # Async SQLAlchemy engine + get_async_session()
│   │   ├── models.py                 # ORM: NewsItem, DailyBriefing, ItemEmbedding, PipelineRun, RawExtraction
│   │   ├── logging.py                # structlog + correlation IDs
│   │   ├── metrics.py                # Prometheus counters + histograms
│   │   └── ssrf.py                   # Shared SSRF protection (validate all resolved IPs, pin connection to validated IP)
│   ├── extractors/                   # Lazy registry (__init__.py), _common.py (record_extraction, raise_if_all_failed, parse_feed, parse_feed_date) + 9 extractors (HN keyword, HN leading, arXiv, RSS, GitHub trending, GitHub search, HF, WebScraper[httpx+readability]; Reddit present but disabled)
│   │   │                            # HN leading: HackerNewsLeadingExtractor — per-domain Algolia url query for authoritative AI domains (anthropic.com, openai.com, ...) caught at 0 points; emits source="hackernews", metadata.lane="leading"
│   │   │                            # GitHub: id "github" = GitHubTrendingExtractor scrapes github.com/trending (HTML, no spoken_language_code: "en" returns old repos), filters AI repos by keyword; id "github_search" = GitHubExtractor (search API)
│   │   │                            # HuggingFace: trending models (filtered: skips quantized re-uploads) + daily papers (with arXiv abstracts)
│   │   │                            # WebScraper: TechCrunch AI + Ars Technica AI (httpx + readability-lxml)
│   │   │                            # article_text.py: not an extractor — fetch_article_texts() downloads the page each new HN story links to (safe_get + readability, in-process cache) into ExtractedItem.article_text, and the date the page declares into metadata.page_published_at (ADR-011); runs after the seen filter (ADR-008)
│   ├── classifiers/                  # Two-phase (keyword pre-filter → LLM), fuzzy event dedup
│   ├── validators/                   # CredibilityValidator
│   ├── api/
│   │   ├── app.py                    # FastAPI app, middleware, lifespan
│   │   ├── auth.py                   # Guest tokens: create_guest_token, require_auth, require_auth_or_guest
│   │   ├── schemas.py                # Pydantic response models
│   │   ├── ratelimit.py              # get_client_ip (limiter key)
│   │   ├── caching.py / errors.py / pagination.py  # Cache-Control, error envelope, paging
│   │   ├── item_detail.py            # Item detail rules: engagement kind by source/HF type, discussion_url
│   │   ├── trend.py                  # /api/stats/trend bucket calendar (ISO weeks/months) + share assembly + fixed distance bands (by_distance)
│   │   └── routes/                   # auth (guest), items, briefings, search, chat, topics, sources, stats, admin
│   ├── feed/                           # Feed algorithm (query-time ranking)
│   │   ├── variant_collapse.py       # Dedup HF model variants (GGUF/GPTQ/AWQ/FP8/FP16/NVFP4/abliterated/censored + param size normalization)
│   │   ├── mmr_ranker.py             # MMR diversification (quality vs source diversity)
│   │   ├── stories.py                # Groups ranked items into stories (lead + coverage) for /top and briefings (ADR-009)
│   │   └── feed_builder.py           # Orchestrator: candidates→collapse→MMR→paginate
│   ├── pipeline/
│   │   ├── pipeline.py               # Thin orchestrator: runs stages in sequence
│   │   ├── composite_scorer.py       # Composite scoring: velocity + relevance + recency + topic
│   │   ├── scheduler.py              # APScheduler tiers (30m/HN, 15m/HN-leading, 60m/RSS+GH+HF+WS, 4h/GitHub-search, daily/arXiv)
│   │   ├── health.py                 # Scheduler liveness: SCHEDULER_STALE_AFTER (45m) + last_run_started_at(), shared by scripts/pipeline_healthcheck.py and src/pipeline/health_rules.py
│   │   ├── health_rules.py           # Pure rules a-f for GET /api/admin/health (no session/settings) — see src/api/routes/admin.py::admin_health
│   │   ├── circuit_breaker.py        # Per-source failure tracking
│   │   ├── dedup.py / validation.py  # In-batch dedup / pre-classification checks
│   │   ├── backfill/                 # Historical backfill (scripts/backfill.py) + recovery.py (2026-08-22→09-12 LLM outage, scripts/recover_outage.py); checkpoint writes are atomic
│   │   └── stages/                   # Composable pipeline stages
│   │       ├── extract.py            # Source extraction + circuit breaker
│   │       ├── classify.py           # Two-phase classification (keyword→LLM) + event dedup + variant collapse
│   │       ├── score.py              # Composite scoring (velocity + relevance + recency + topic)
│   │       ├── seen_filter.py        # Persistent dedup: URL hash + title similarity vs DB
│   │       └── store.py              # DB upsert (url_hash GREATEST) + embedding generation (512-dim; concurrent runs split the pending items via SKIP LOCKED)
│   ├── rag/                          # embeddings, retriever, chat (SSE streaming)
│   └── mcp/                          # MCP server (ADR-006: search, get_item, find_similar, topic_trend, get_top; stateless streamable-http; GET /health, ADR-004) + async client + models (structured output)
├── frontend/                         # React 19 (Vite + Shadcn UI + Tailwind CSS 4)
│   └── src/
│       ├── lib/                      # api.ts, auth.ts (guest tokens), abortable.ts, constants.ts, types.ts
│       ├── hooks/                    # use-api-query, use-document-title, use-scroll-direction, use-theme
│       ├── components/               # layout, app-nav, news-card, filters, ui/ (shadcn)
│       └── pages/                    # Admin, Briefing, Discover, FeedPage, Search, Timeline
├── tests/                            # unit, integration, security
│                                      # unit/test_extractor_contract.py: every source in EXTRACTOR_REGISTRY against total failure, partial failure and empty answer; a source not there yet is a strict xfail (hackernews_leading, left undecided in #77)
├── scripts/                          # backup, health_check, pipeline_healthcheck, rescore_composite, rescore_all, bench_classifier,
│                                      # backfill (historical), recover_outage (2026-09 outage), capture_admin_health (screenshot)
└── docs/                             # architecture, ADRs, plans, runbooks, milestone-history
```

## Database Schema

### Tables
- **news_items**: id(UUID PK), title, summary, url, source, topic, relevance_score, dev_value_score, credibility_score, composite_score, priority, trending, published_at, created_at, content_hash(UNIQUE), url_hash, full_text, author, score, source_created_at, metadata(JSONB), language(VARCHAR DEFAULT 'en'), search_vector(tsvector)
  Indexes: published_at, topic, source, (source, published_at), (topic, published_at), url_hash(UNIQUE, partial: not null), score, composite_score, created_at, effective date DESC (coalesce(published_at, created_at)), same partial on trending, GIN(search_vector)
  FTS: search_vector is trigger-maintained as to_tsvector('simple', title+full_text+summary+source) (migration 019 — integration tests install it from the 019 module loaded by path) and queried via the GIN index by /api/search — no ILIKE fallback; prefix match on lexemes of 3+ chars, exact below (ADR-005); no substring. Legacy idx_news_items_fts (001, dead since F-16) dropped in 019.
  Constraint: valid_topic CHECK (models, papers, agents, products, tools, open_source, regulation)
- **raw_extractions**: id(UUID PK), source, source_id, raw_json(JSONB), extracted_at, backfill_batch — raw API responses kept for reprocessing; UNIQUE(source, source_id)
- **daily_briefings**: date(DATE PK), total_items, items_extracted, items_after_dedup, items_filtered, trending_count, duration_seconds, sources_used(JSONB), generated_at
- **pipeline_runs**: id(UUID PK), started_at(TIMESTAMPTZ), duration_seconds, status(String(20): success/empty/error/interrupted/degraded), sources(JSONB), items_extracted, items_after_dedup, items_seen_filtered, items_classified, items_validated, items_stored, error_message(sanitized when served), correlation_id
  Indexes: started_at, status. `interrupted` = run cancelled (e.g. redeploy SIGTERM), persisted on its own session; `degraded` = run stored items but an embedding batch failed.
- **item_embeddings**: item_id(UUID FK→news_items PK), model(TEXT PK), embedding(vector(512)), created_at
  Indexes: HNSW(embedding vector_cosine_ops)

> `users`, `otp_codes`, `webauthn_credentials` were dropped in migration 018 (web pública guest-only — see ADR-002). `downgrade()` recreates the schema but not the data.

## API Endpoints

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| GET | /health | No | Health check (200/503) |
| GET | /metrics | No | Prometheus (not routed by the public nginx) |
| POST | /api/auth/guest | No | Get guest token (read-only, 24h TTL, 10/min) |
| GET | /api/items | Guest/JWT | List items (filters: source, topic, date_from, date_to, trending, limit, offset; `date_from > date_to` → 422) |
| GET | /api/items/count | Guest/JWT | Count matching items (filters: source, topic, date_from, date_to; `date_from > date_to` → 422) |
| GET | /api/items/latest | Guest/JWT | Latest items (sort=relevance uses FeedBuilder with time filter + live rescore + MMR, sort=recent is chronological with 48h window) |
| GET | /api/items/today | Guest/JWT | Today's items by effective date |
| GET | /api/items/by-date/{date} | Guest/JWT | Items for specific date |
| GET | /api/items/trending | Guest/JWT | Trending items |
| GET | /api/items/top | Guest/JWT | Top stories by composite_score: each lead item + `coverage` (other items of the same story; `null` = no embedding yet, not compared). `limit`/`offset` count stories, `offset` ≤ 200 (ADR-009) |
| GET | /api/items/{id} | Guest/JWT | Item detail: + `full_text` (untruncated), `discussion_url` (HN thread), `engagement {kind: points\|stars\|downloads\|upvotes, value}` or null (ADR-006) |
| GET | /api/items/{id}/similar | Guest/JWT | Similar via pgvector cosine (404 `NOT_FOUND` if the item doesn't exist, 404 `EMBEDDING_NOT_FOUND` only if it exists but has no embedding yet) |
| GET | /api/briefings/{date} | Guest/JWT | Daily briefing (resilient — synthesizes if no row); `items` are stories with `coverage`, as in `/top` |
| GET | /api/briefings | Guest/JWT | Recent briefings |
| GET | /api/search | Guest/JWT | Full-text search (FTS, sort_by; filters: topic, source, date_from, date_to; `q` ≤ 200 chars; `date_from > date_to` → 422) |
| GET | /api/search/semantic | Guest/JWT | Semantic search, exact cosine scan (filters: topic, source, date_from, date_to; `q` ≤ 200 chars; `date_from > date_to` → 422; `recent_first=true` searches 30d first — web default, MCP passes false; 503 `EMBEDDING_UNAVAILABLE` if the embedding provider fails — never a silent empty list) |
| GET | /api/sources | Guest/JWT | Sources with item counts |
| GET | /api/topics | Guest/JWT | Enabled topics |
| GET | /api/stats/* | Guest/JWT | summary, by-source, by-topic, by-date, by-topic-date, by-source-date, trending-timeline, score-distribution, trend (`q` ≤ 200 chars, `method=keyword\|semantic`, `granularity=week\|month`, `since` ≤ 730d; buckets with count/total_in_bucket/share/by_source; `method=semantic` adds `max_distance` (0.20-0.60, default 0.40) and per-bucket `by_distance` (cumulative at 5 fixed bands) and returns 503 `EMBEDDING_UNAVAILABLE` if the embedding provider fails; 20/min) |
| POST | /api/chat | JWT (`require_auth`) | RAG Q&A (SSE streaming, 10/min) — inaccessible from the web: there is no current issuer of full (non-guest) user tokens. Kept for a possible future token issuer (e.g. MCP) so the LLM spend stays gated, not open to any guest. |
| GET | /api/admin/audit | Guest/JWT | Item audit (dedup/scoring details) |
| GET | /api/admin/pipeline-runs | Guest/JWT | `pipeline_runs` history with per-stage counts (error messages sanitized) |
| GET | /api/admin/freshness | Guest/JWT | Per-source freshness (last item, gap) |
| GET | /api/admin/health | Guest/JWT | Health alerts derived from `pipeline_runs`, source freshness and config (rules in `src/pipeline/health_rules.py`); generic messages, no setting values leak |

Pagination: all paginated endpoints return `X-Total-Count` header (in `/api/items/top` and `/api/briefings/{date}` it counts items, not stories).
Errors: `{"error": {"code": "UPPER_SNAKE_CASE", "message": "..."}}`. A null byte in any query parameter, or in the chat `question`/`topic`, → 422 `VALIDATION_ERROR` (`reject_null_bytes` / `check_null_byte` in `src/api/errors.py`).
Auth: Guest token only (24h TTL, read-only). `Authorization: Bearer`.
Guest tokens: `POST /api/auth/guest` → JWT with `role: "guest"`. Public endpoints use `require_auth_or_guest`. Chat requires `require_auth` (rejects guests, and nothing currently issues non-guest tokens).
Rate limiting: per client IP (`get_client_ip` — rightmost non-private X-Forwarded-For, trusts only private/docker-network proxies). Per-route limits (10-30 req/min, see `@limiter.limit(...)` in each router). MemoryStorage (slowapi default): per-worker counters, not shared across processes. The MCP server forwards the caller's `X-Forwarded-For`, so MCP clients get their own buckets too, and Traefik limits `/ai-news/mcp` by `RemoteAddr` (ADR-006, ADR-001 amendment). The API logs `api_request` with `client_ip` for every request except `/health` and `/metrics`.
Chat SSE: OpenAI-style events (`event: message/error/done`, `data: {id, type, content}`).
Caching: `items`, `briefings`, `stats`, `sources` and `topics` set `Cache-Control: public, max-age=60` on 2xx responses via `src/api/caching.set_cache_header()`. Never on `search`, `admin`, `auth`, `chat`, or any error response. `items`/`briefings` listing queries also defer `full_text`/`search_vector` (never `metadata_`, read by `composite_scorer.score_newsitem`) since `NewsItemResponse` never serializes them.
Embeddings: similarity search (`/api/items/{id}/similar` and `Retriever.retrieve`) filters by `settings.embedding_model` so results never mix distances from different embedding models. Semantic search forces an exact scan (`SET LOCAL enable_indexscan = off`): HNSW returns at most `hnsw.ef_search` (40) rows and filters after the ANN step. The semantic trend calls the same guard before its grouped query, but there it's a **structural no-op**, not a plan change: HNSW only implements `ORDER BY <-> LIMIT n` scans (`pg_amop`: `hnsw`/`vector_cosine_ops` registers only an ordering operator, `amoppurpose = 'o'`), never a `WHERE distance < x` filter, so the planner never picks it for that `GROUP BY`-without-`ORDER BY LIMIT` query shape, guard or no guard (verified with `EXPLAIN ANALYZE`). Kept defensively in case the query shape changes to add `ORDER BY distance LIMIT` (ADR-006).

**Observability note**: the `pipeline-cron` process (scheduler) does not expose `/metrics` — only `app.py`
(the API) does. The real operational source of truth for the pipeline is the `pipeline_runs` table
(status: `success`/`empty`/`error`/`interrupted`/`degraded`), queried via `/api/admin/pipeline-runs`.

## Configuration

All config via env vars. `src/core/config.py` is the full list with defaults; `.env.example` has only what must be filled in.

Key defaults: `ANTHROPIC_MODEL=claude-haiku-5-5`, `ANTHROPIC_EFFORT=low`, `MIN_RELEVANCE_SCORE=0.8` (see ADR-007 and ADR-003; 4xx/no-credit/spend-cap LLM errors fail the run, only transient errors fall back to keywords once the SDK retries are exhausted; a missing `ANTHROPIC_API_KEY` means keyword-only classification; an unusable LLM response — refusal, empty, truncated, or not a JSON array — also falls back to keywords for that batch, logging `llm_response_not_parseable` and incrementing `ainews_llm_parse_failures_total`; per-item title and up to 2,000 chars of text are wrapped in `<item_content idx="N">` delimiters with `<`/`>` escaped, and the system prompt states that content is untrusted data, never instructions — see #15; `scripts/bench_classifier.py --dataset <labels.jsonl> [--dry-run]` measures the ADR-003 metrics (recall/FP/cost) via `LLMClassifier._classify_batch`, the same accept/reject decision production uses), `EMBEDDING_MODEL=text-embedding-3-small`, `ENABLED_SOURCES=hackernews,hackernews_leading,arxiv,rss,github,github_search,huggingface,webscraper` (Reddit disabled), `/api/stats/trend?method=semantic max_distance=0.40` (request param, not a server setting — no global threshold, see ADR-006)
Feed algorithm: `FEED_MMR_LAMBDA=0.7` (0=diverse, 1=quality), `FEED_CANDIDATE_MULTIPLIER=5` (pool size = limit × N)
Composite scoring weights: `COMPOSITE_W_VELOCITY=0.35`, `COMPOSITE_W_RELEVANCE=0.30`, `COMPOSITE_W_RECENCY=0.20`, `COMPOSITE_W_TOPIC=0.15`
Velocity thresholds (p95-calibrated; velocity uses the item age at capture, also in the live rescore): `VELOCITY_THRESHOLD_GITHUB=1000.0` (stars/day; `github` uses the page's `stars_today`, `github_search` uses total stars / repo age), `VELOCITY_THRESHOLD_HACKERNEWS=100.0` (points/hour, measured at capture; stories whose URL is on `HN_AUTHORITATIVE_DOMAINS`, except huggingface.co, community.openai.com and chat.openai.com, get the higher of this score and the one without velocity used for RSS: ADR-010; HN pages more than 14 days old when submitted get no recency: ADR-011), `VELOCITY_THRESHOLD_HUGGINGFACE=1000000.0` (downloads)
Scheduler: HN every 30min (since 6h), HN-leading every 15min (since 2h), RSS+GitHub-trending+HF+WebScraper every 60min (since 3h), GitHub-search every 4h/240min (since 12h), arXiv daily cron 01:30 UTC (since 24h). Reddit NOT scheduled (disabled by default). Circuit breaker: 3 failures → 1h cooldown.
Auth: Guest tokens only (public, read-only, 24h TTL). No registered users, no login — OTP/Resend and WebAuthn/passkeys were removed (see ADR-002).

## Testing

```bash
# All tests
pytest tests/ -v

# Unit tests only
pytest tests/unit/ -v

# Integration and security (need PostgreSQL with pgvector; run them in separate processes, see #14)
pytest tests/integration/ -m integration
pytest tests/security/ -m security

# Frontend (from frontend/)
bun run lint && bun run test && bun run build

# With coverage
coverage run -m pytest tests/ && coverage report

# Fast subset (pre-push)
pytest tests/ -x --timeout=30 -q
```

**Coverage target**: 80% minimum (enforced in CI, unit tests only)

## CI/CD Pipeline

### CI (on push/PR to main) — `.github/workflows/ci.yml`
1. **Lint** (parallel): `ruff check .`, `ruff format --check .`, `bandit -r src/`
2. **Type Check** (parallel): `pyright .`
3. **Frontend** (parallel, in `oven/bun:1-alpine`, the image of `frontend/Dockerfile`): `bun install --frozen-lockfile`, `lint`, `test`, `build`
4. **Unit Tests** (needs lint+typecheck): `alembic upgrade head && alembic check`, `coverage run -m pytest tests/unit/`, `coverage report --fail-under=80`
5. **Integration** (needs test): `pytest tests/integration/`, `pytest tests/security/`
6. **Deploy** (needs integration + frontend, main push only): Coolify webhook. Green only means the webhook answered, not that the new version is up

### CD (automated via Coolify webhook)
- **Trigger**: the Deploy job calls `POST /api/v1/deploy?uuid=<service-uuid>` on Coolify API
- **Gate**: `vars.COOLIFY_DEPLOY_ENABLED == 'true'` (kill switch in GitHub Variables)
- **Secrets**: `COOLIFY_WEBHOOK` (deploy URL), `COOLIFY_TOKEN` (API bearer token)
- **What Coolify does**: pulls latest code, builds Docker images, restarts containers
- **Compose file**: `docker-compose.coolify.yml` (Traefik labels, 5 services: db, api, frontend, mcp, pipeline-cron)
- **Rollback**: via Coolify UI deployment history, or revert commit on main

## Risk-Based Autonomy

| Track | Risk | Examples | Gate |
|-------|------|----------|------|
| **A** | Low | Docs, tests, config | CI passes -> auto-deploy |
| **B** | Medium | New extractor, API changes | CI + integration tests -> auto-deploy |
| **C** | High | DB migrations, security, pipeline core | CI + **human review** (PR required) |
