# AI News Platform

Plataforma de agregacion, clasificacion y busqueda de noticias de inteligencia artificial.
Extrae noticias de 9 fuentes, las clasifica con LLM, almacena en PostgreSQL con embeddings
vectoriales, y las sirve a traves de una API REST + frontend React.

**100% construido por agentes de IA. Cero lineas de codigo escritas por un humano.**

## Que hace

- **Extraccion automatica** de HackerNews, HackerNews Leading, arXiv, Reddit, RSS, GitHub Trending, GitHub Search, HuggingFace y sitios web configurables
- **Clasificacion inteligente** — two-phase: keyword pre-filter (0 matches reject) + LLM para el resto, con el texto del articulo enlazado en las stories de HN. Fuzzy event dedup entre sources
- **Feed con ranking** — composite scoring (velocidad + relevancia + recencia), variant collapse para modelos HF duplicados, diversificacion MMR
- **Busqueda full-text** (PostgreSQL tsvector) + **busqueda semantica** (pgvector 512-dim cosine similarity)
- **Chat RAG** — preguntas sobre las noticias con respuestas via SSE streaming (solo API, no accesible desde la web)
- **Acceso publico** — tokens de invitado de solo lectura, sin registro ni login
- **Dedup persistente** — URL hash unique index + title similarity contra DB (cross-source, cross-tier)
- **Observabilidad** — pipeline_runs table con stats por etapa, admin API endpoints (audit, freshness, pipeline-runs)
- **Pipeline programado** — 5 tiers de frecuencia (15min / 30min / 60min / 4h / diario) con circuit breaker y seen filter

## Stack

| Capa | Tecnologia |
|------|-----------|
| Backend | Python 3.12, FastAPI, SQLAlchemy async, asyncpg |
| Base de datos | PostgreSQL 16 + pgvector |
| Frontend | React 19, TypeScript, Vite, Tailwind CSS 4, Shadcn UI |
| LLM | Anthropic (Claude Haiku 5.5) |
| Embeddings | OpenAI text-embedding-3-small (512 dims) |
| Infra | Docker Compose, Traefik, Nginx, Coolify, Hetzner VPS (4GB) |
| CI/CD | GitHub Actions → Coolify webhook auto-deploy |
| Observabilidad | structlog (JSON), Prometheus, pipeline_runs table, admin API |

## Inicio rapido

```bash
# Clonar y configurar
git clone <repo> && cd ai-news-platform
cp .env.example .env  # Rellenar secretos (JWT_SECRET de 32+ caracteres)

# Entorno de desarrollo
python -m venv .venv && source .venv/bin/activate
pip install -e ".[api,pipeline,dev]"

# Base de datos
docker compose up db -d
set -a && source .env && set +a   # Alembic no lee .env
alembic upgrade head

# API
uvicorn src.api.app:app --reload --port 8000

# Frontend
cd frontend && bun install && bun run dev

# Pipeline (ejecucion manual)
python -m src.main
```

### Produccion

Coolify despliega `docker-compose.coolify.yml` en cada push a `main` con la CI en verde. Ver
[`docs/runbooks/deployment.md`](docs/runbooks/deployment.md).

## Estructura del proyecto

```
ai-news-platform/
├── src/
│   ├── api/           # FastAPI app, auth, routes
│   ├── extractors/    # 9 extractors (HN, HN-leading, arXiv, Reddit, RSS, GitHub Trending, GitHub Search, HF, WebScraper)
│   ├── classifiers/   # Two-phase (keyword→LLM), fuzzy event dedup
│   ├── validators/    # Credibility validation
│   ├── pipeline/      # Orchestrator + 5 stages (extract/classify/score/seen_filter/store), scheduler, scoring
│   ├── feed/          # Feed algorithm (variant collapse, MMR diversification)
│   ├── rag/           # Embeddings (512-dim), retriever, chat service (SSE)
│   ├── mcp/           # MCP server + client
│   └── core/          # Config, models, database, logging, metrics
├── frontend/          # React 19 + Vite + Shadcn UI
├── tests/             # Unit, integration y security
├── alembic/           # Migraciones de DB
├── docs/              # Arquitectura, ADRs, planes, runbooks
└── scripts/           # Backup, health checks, rescore, backfill
```

## Servidor MCP

La plataforma expone un servidor [MCP](https://modelcontextprotocol.io) publico en
`https://pguerrero.me/ai-news/mcp` con 5 tools de solo lectura pensadas para descubrimiento
(ADR-006): `search` (semantica o keyword, con filtros), `get_item` (texto completo y engagement),
`find_similar`, `topic_trend` (¿sube un tema?) y `get_top` (mejores historias en una ventana).
Salida estructurada; no requiere autenticacion ni instalacion.

> URL migrada de `/mcp` a `/ai-news/mcp` (ver `docs/MIGRATION-ai-news-path.md`); reapunta la config de tu cliente si usabas la anterior.

**Claude Code:**

```bash
claude mcp add --transport http ainews https://pguerrero.me/ai-news/mcp
```

**claude.ai** (web/desktop): Settings → Connectors → Add custom connector → URL `https://pguerrero.me/ai-news/mcp`.

**Otros clientes MCP** (config JSON generica para clientes con soporte streamable HTTP):

```json
{
  "mcpServers": {
    "ainews": {
      "type": "http",
      "url": "https://pguerrero.me/ai-news/mcp"
    }
  }
}
```

Tambien puede ejecutarse en local via stdio contra la API publica:

```bash
MCP_API_BASE_URL=https://pguerrero.me/ai-news python -m src.mcp.server
```

El endpoint tiene rate limiting por IP del cliente (3 req/s, burst 10). Detalles de despliegue en
[`docs/adr/001-remote-mcp-server.md`](docs/adr/001-remote-mcp-server.md).

## Quality gates

```bash
ruff check . && ruff format --check .   # Lint + formato
pyright .                                # Type checking
pytest tests/ -x --timeout=30           # Tests
(cd frontend && bun run lint && bun run test && bun run build)
bandit -r src/                           # Seguridad
```

## Documentacion

- [`AGENTS.md`](AGENTS.md) — Guia del agente: file map, endpoints, esquema DB, CI/CD
- [`CLAUDE.md`](CLAUDE.md) — Convenciones de codigo y principios de ingenieria
- [`docs/architecture/`](docs/architecture/) — Overview de arquitectura con diagramas + ADRs
- [`docs/plans/`](docs/plans/) — Design docs, planes de implementacion, backlog
- [`docs/runbooks/`](docs/runbooks/) — Guias operativas (deploy, backup, troubleshooting)

## Numeros

A 2026-12-23:

| Metrica | Valor |
|---------|-------|
| Commits | ~750 |
| Backend (Python) | ~9,800 LOC |
| Frontend (TypeScript) | ~4,000 LOC |
| Tests | ~19,800 LOC |
| Tests passing | ~1,300 |
| Coverage | 93% |
| Design docs | ~150 |
| Codigo humano | 0 lineas |

## Licencia

Codigo publico para consulta. Todos los derechos reservados.

No se concede licencia de uso, copia, modificacion ni distribucion. El repositorio
es visible con fines de demostracion y portfolio; no es software de codigo abierto.
