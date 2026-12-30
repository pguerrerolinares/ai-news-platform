# Architecture Overview

> **Last updated**: 2026-12-23 | **Status**: Production (pguerrero.me/ai-news)
>
> Diagrams of the system. The file map, endpoints, tables, configuration and CI stages are in [AGENTS.md](agents.md).

## System Architecture

Coolify runs `docker-compose.coolify.yml` on a Hetzner VPS (4GB RAM, ~5 EUR/month).

```mermaid
graph TB
    subgraph Internet
        SRC[Sources: HackerNews, arXiv, RSS,<br/>GitHub, HuggingFace, web pages]
        LLM[Anthropic Claude]
        EMB[OpenAI Embeddings]
    end

    CLIENT[Browser<br/>React 19 + Shadcn UI]
    AGENT[MCP clients]
    TR[Traefik<br/>TLS + routing + MCP rate limit]

    subgraph "docker-compose.coolify.yml"
        FE[frontend<br/>nginx: static build + /api proxy]
        MCP[mcp<br/>5 read-only tools]
        FA[api<br/>FastAPI, uvicorn 2 workers]
        PIPE[pipeline-cron<br/>APScheduler + pipeline]
        DB[(db<br/>PostgreSQL 16 + pgvector + FTS)]
    end

    CLIENT --> TR
    AGENT --> TR
    TR -->|/ai-news| FE
    TR -->|/ai-news/mcp| MCP
    FE --> FA
    MCP --> FA
    FA --> DB
    FA -.- EMB
    FA -.->|RAG chat| LLM

    SRC --> PIPE
    PIPE --> DB
    PIPE -.- LLM
    PIPE -.- EMB

    style DB fill:#336791,color:#fff
```

The scheduler runs only in `pipeline-cron`: the `api` service sets `SCHEDULER_ENABLED=false`.

## Data Flow — Pipeline

The pipeline runs on a multi-tier schedule (15min / 30min / 60min / 4h / daily) with per-source circuit breakers.

```mermaid
flowchart LR
    subgraph Extract
        E1[HackerNews<br/>every 30min<br/>since 6h]
        E1B[HackerNews Leading<br/>every 15min<br/>since 2h]
        E3[RSS<br/>every 60min]
        E4[GitHub Trending<br/>every 60min]
        E5[HuggingFace<br/>every 60min<br/>quant filter + papers]
        E6[WebScraper<br/>every 60min]
        E4S[GitHub Search<br/>every 4h<br/>pushed>=date, since 12h]
        E7[arXiv<br/>daily 01:30]
        E2[Reddit<br/>disabled by default]
    end

    subgraph Process
        DD[Dedup<br/>content + URL]
        SF[Seen Filter<br/>URL hash + title vs DB]
        VL[Pre-validation<br/>title + URL required]
        AT[Linked articles<br/>HN stories]
        CL[Classify<br/>keyword pre-filter, then LLM]
        ED[Event Dedup<br/>fuzzy titles]
        VC[Variant Collapse<br/>HF models]
        CS[Composite Score<br/>velocity + relevance<br/>+ recency + topic]
        CR[Credibility<br/>Validation]
    end

    subgraph Store
        DB[(PostgreSQL)]
        BR[Daily<br/>Briefing]
        EM[Generate<br/>Embeddings]
        RUN[pipeline_runs row]
    end

    E1 & E1B & E3 & E4 & E5 & E6 & E4S & E7 --> DD
    DD --> SF --> VL --> AT --> CL --> ED --> VC --> CS --> CR
    CR --> DB --> BR --> EM --> RUN
```

### Pipeline Schedule

| Tier | Sources | Interval | Extraction Window |
|------|---------|----------|-------------------|
| 1 | HackerNews | 30 min | 6 hours |
| 1b | HackerNews Leading | 15 min | 2 hours |
| 2 | RSS, GitHub (trending), HuggingFace, WebScraper | 60 min | 3 hours |
| 2b | GitHub Search | 4 hours (240 min) | 12 hours |
| 3 | arXiv | Daily 01:30 UTC | 24 hours |

Reddit is registered but **disabled by default** and not scheduled.

Circuit breaker: 3 consecutive failures → 1 hour cooldown per source.

## Data Flow — API Request

```mermaid
flowchart LR
    Browser[React App] -->|HTTPS| Traefik --> Nginx
    Nginx -->|proxy_pass| FastAPI

    subgraph FastAPI
        MW[Middleware<br/>CORS + Security Headers<br/>+ Body Limit + Metrics]
        AUTH[JWT Auth<br/>require_auth / require_auth_or_guest]
        ROUTE[Route Handler]
    end

    FastAPI -->|query| DB[(PostgreSQL)]

    subgraph "Feed Algorithm (/items/latest)"
        TW[Time Window<br/>48h → 72h → 168h]
        RS[Live Rescore<br/>CompositeScorer]
        VC2[Variant Collapse]
        MMR[MMR Diversification<br/>λ=0.7]
        PAG[Paginate]
    end

    ROUTE --> TW --> RS --> VC2 --> MMR --> PAG
    PAG -->|JSON + X-Total-Count| Browser

    subgraph "RAG Chat (/chat)"
        RET[Vector Retriever<br/>pgvector cosine]
        CTX[Build Context<br/>top-k items]
        LLM[LLM Generate<br/>streaming]
        SSE[SSE Response]
    end

    ROUTE --> RET --> CTX --> LLM --> SSE
    SSE -->|event stream| Browser
```

## Interface Architecture

Every major component is defined as an ABC. New implementations extend the system
without modifying existing code (Open/Closed Principle).

```mermaid
classDiagram
    class BaseExtractor {
        <<abstract>>
        +source_name: str
        +extract(since_hours) list~ExtractedItem~
    }
    class BaseClassifier {
        <<abstract>>
        +classify(items) list~ClassifiedItem~
    }
    class BaseValidator {
        <<abstract>>
        +validate(items) list~ClassifiedItem~
    }

    BaseExtractor <|-- HackerNewsExtractor
    BaseExtractor <|-- HackerNewsLeadingExtractor
    BaseExtractor <|-- ArxivExtractor
    BaseExtractor <|-- RedditExtractor
    BaseExtractor <|-- RSSExtractor
    BaseExtractor <|-- GitHubTrendingExtractor
    BaseExtractor <|-- GitHubExtractor
    BaseExtractor <|-- HuggingFaceExtractor
    BaseExtractor <|-- WebScraperExtractor

    BaseClassifier <|-- LLMClassifier
    BaseClassifier <|-- KeywordClassifier

    BaseValidator <|-- CredibilityValidator
```

## Authentication Flow

The web is public and guest-only: no accounts, no login (ADR-002).

```mermaid
sequenceDiagram
    participant F as Frontend / MCP server
    participant A as API

    F->>A: POST /api/auth/guest
    A-->>F: access_token (role=guest, 24h TTL)
    F->>A: GET /api/... (Authorization: Bearer)
    A-->>F: Read-only data
    F->>A: POST /api/chat
    A-->>F: 401 GUEST_NOT_ALLOWED
```

Nothing currently issues non-guest tokens, so `/api/chat` is not reachable from the web.

## Security Model

- **Auth**: guest JWTs (read-only, 24h TTL). Read endpoints use `require_auth_or_guest`; chat uses `require_auth`, which rejects guests
- **SSRF**: All external URL fetches check for private IP ranges
- **Headers**: X-Content-Type-Options, X-Frame-Options, Referrer-Policy, Permissions-Policy, X-XSS-Protection and HSTS (not in debug) on every API response, including 413, CORS preflight and unhandled 500
- **Body limit**: 1MB max request body (ASGI middleware), counted on the received bytes when there is no `Content-Length`
- **Rate limiting**: slowapi per client IP, 10-30 req/min depending on the route; Traefik also limits `/ai-news/mcp`
- **Scanner blocking**: Nginx returns 444 (connection drop) for wp-admin, phpMyAdmin, .env, .git probes
- **Secrets**: `.env` file, never committed, `JWT_SECRET` validated at startup (fail-fast on insecure defaults)
- **Scanning**: bandit in CI, ruff security rules (S-series)
- **Network**: Traefik TLS termination, HTTPS via Let's Encrypt

## Observability

- **Logging**: structlog JSON with `correlation_id` per pipeline run / API request
- **Metrics**: Prometheus counters and histograms at `/metrics` of the `api` service, not routed by its nginx. `pipeline-cron` does not expose metrics
- **Run tracking**: Per-stage stats (items extracted/deduped/filtered/stored, failures, duration) persisted to the `pipeline_runs` table on every pipeline run; surfaced via the admin API (audit, freshness, pipeline-runs). No push-alert channel — observability is pull-based.

## Feed Algorithm

The feed ranking system replaces simple chronological ordering with quality-aware diversification:

```mermaid
flowchart TD
    subgraph "Composite Score (per item)"
        V[Velocity<br/>stars/day, points/hr<br/>weight: 0.35]
        R[Relevance<br/>LLM score<br/>weight: 0.30]
        T[Recency<br/>48h decay<br/>weight: 0.20]
        TP[Topic<br/>bonus for trending topics<br/>weight: 0.15]
        V & R & T & TP --> CS[composite_score<br/>0.0 — 1.0]
    end

    subgraph "Feed Builder (query-time)"
        CAN[Fetch Candidates<br/>limit × 5 pool<br/>48h → 72h → 168h] --> LR[Live Rescore<br/>fresh composite_score]
        LR --> COL[Variant Collapse<br/>HF model dedup]
        COL --> MMR[MMR Diversification<br/>λ=0.7 quality vs diversity]
        MMR --> PAG[Paginate<br/>offset + limit]
    end

    CS --> CAN
```

## CI/CD Pipeline

```mermaid
flowchart LR
    PUSH[Push to main] --> LINT[Lint<br/>ruff check + format]
    PUSH --> TYPE[Type Check<br/>pyright]
    PUSH --> FRONT[Frontend<br/>lint + test + build]
    LINT & TYPE --> TEST[Unit Tests<br/>pytest + coverage ≥80%]
    TEST --> INT[Integration<br/>+ Security Tests]
    INT & FRONT --> DEPLOY[Deploy<br/>Coolify webhook]
    DEPLOY --> COOLIFY[Coolify rebuilds<br/>Docker containers]

    style DEPLOY fill:#2d6a4f,color:#fff
```

**Kill switch**: `COOLIFY_DEPLOY_ENABLED` GitHub Variable (set to `false` to disable auto-deploy).
