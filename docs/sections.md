# Secciones del código para fábricas en paralelo

Medido: b2fd54e 2026-12-23

Mapa para campañas de simplificación y optimización con varias fábricas a la vez. Siete secciones:
cinco en la ola 1 y dos en la ola 2. Lo verifica `sections-check` (plugin `exo`, skill `sections`).

Campaña cerrada el 2026-12-23: las siete secciones están mergeadas (PRs #27, #29, #35, #36, #39, #45 y
#47). Las cifras, las pistas y «Ramas en curso» son de antes de empezar; para otra campaña, mide de nuevo.

Criterio de mejora (extracto con recortes; fuente: nota `core` de ingeniería y decisión de la KB del
dueño, privada):

> - **Rule of Least Power** (Berners-Lee y Mendelsohn, W3C TAG Finding, 23-02-2006). **Al decidir**:
>   antes de código, prueba con datos; antes de un lenguaje Turing-completo, uno declarativo que se
>   pueda validar, diffear y razonar sin ejecutarlo (agentes incluidos).
> - **Worse is better** (Richard P. Gabriel, 1990): *«It is more important for the implementation to
>   be simple than the interface»*. **Lo invalida** que la simplicidad de implementación traslade el
>   coste a quien usa o mantiene (bugs que el usuario tiene que esquivar) o que te ate.
> - Juntos dicen «el lenguaje más pobre que cubra el caso, con el intérprete más corto que lo
>   ejecute».
> - **Stacks y componentes estándar antes que hechos a mano**: lo que se escriba a mano se declara
>   como decisión con su porqué.
> - **En runtime de producto, cada llamada a un LLM que el determinismo pueda sustituir sobra, aunque
>   cueste céntimos**.

| Id | Sección | Ola | Recursos | Líneas (código + tests) |
|---|---|---|---|---|
| A1 | Extractores | 1 | — | 1.875 + 3.921 |
| A2 | Clasificación, credibilidad y ranking | 1 | — | 2.339 + 3.452 |
| A3 | Pipeline, scheduler y backfill | 1 | bd-test | 2.927 + 4.436 |
| A4 | API de lectura, RAG y MCP | 1 | bd-test | 3.123 + 6.543 |
| A5 | Frontend | 1 | puerto de `vite preview` | 6.554 + 634 |
| N1 | Núcleo, esquema, contratos y shell de la API | 2 | bd-test, cadena de migraciones | 2.777 + 2.256 |
| N2 | CI, contenedores, dependencias y docs vivas | 2 | puertos 80, 443 y 5432 (compose) | 3.568 + 0 |

`bd-test`: los defaults de test apuntan todos a `ainews_test` en `localhost:5432`. Cada sección usa su
propia base de datos (`createdb fabrica_<id en minúsculas>`) y exporta `DATABASE_URL` y
`DATABASE_URL_SYNC`; los conftest de integración y seguridad usan `setdefault` y las respetan. Sin
eso, A3 y A4 no corren tests de integración a la vez. Si no hay Postgres local en el 5432, vale un
contenedor desechable con la imagen `pgvector/pgvector:pg16` en otro puerto; bórralo al acabar.

A1, A2, A3 y N1 quedan por debajo de las 3 k líneas de código orientativas: el repo es pequeño y se ha
cortado por cohesión. Las cifras no cuentan `bun.lock`.

## Ramas en curso

Medido el 2026-12-23. Una sola rama lleva commits sobre `origin/main`:

- PR [ai-news-platform#21](https://github.com/pguerrerolinares/ai-news-platform/pull/21)
  (`fix/github-trending-source`) toca **A1** (`src/extractors/github_trending.py` y su test), **A2**
  (`src/pipeline/composite_scorer.py` y su test) y **N2** (`AGENTS.md`). Mergéalo antes de lanzar A1
  y A2, o esas dos tendrán que rebasar.

## Ola 1

### A1 — Extractores

Ola: 1 · Recursos: —

Pistas (no son tareas): `webscraper.py` (300), `rss.py` (255) y `arxiv.py` (222) son los más grandes.
Nueve extractores repiten el mismo arranque (settings, logging, métricas): mirar qué parte es
repetición real. `HackerNewsExtractor` y `HackerNewsLeadingExtractor` comparten fuente.
`webscraper_max_concurrent` solo aparece en su definición de config y en tests (la config es de N1).

```pathspec
src/extractors/
:(exclude)src/extractors/__init__.py
:(exclude)src/extractors/base.py
tests/unit/test_arxiv_extractor.py
tests/unit/test_github_extractor.py
tests/unit/test_github_trending.py
tests/unit/test_hackernews_extractor.py
tests/unit/test_hackernews_leading_extractor.py
tests/unit/test_html_decoding.py
tests/unit/test_huggingface_extractor.py
tests/unit/test_reddit_extractor.py
tests/unit/test_rss_extractor.py
tests/unit/test_webscraper_extractor.py
```

### A2 — Clasificación, credibilidad y ranking

Ola: 1 · Recursos: —

Incluye `src/pipeline/composite_scorer.py`: lo usan `src/feed` y los dos scripts de rescore, y su
cohesión está con el ranking.

Pistas (no son tareas): `credibility.py` (458), `llm.py` (351) y `keyword.py` (293) son los más
grandes. En `credibility.py`, `_jaccard_similarity` y `_is_duplicate_or_similar` solo las usan los
tests. `rescore_all.py` y `rescore_composite.py` parecen solaparse; `rescore_composite.py` no tiene
test propio. Los umbrales y prompts con issue abierta (#3, #5, #6, #7, #8, #12) cambian
comportamiento: no son de esta campaña.

```pathspec
src/classifiers/
:(exclude)src/classifiers/__init__.py
:(exclude)src/classifiers/base.py
src/validators/
:(exclude)src/validators/__init__.py
:(exclude)src/validators/base.py
src/feed/
src/pipeline/composite_scorer.py
scripts/bench_classifier.py
scripts/rescore_all.py
scripts/rescore_composite.py
tests/unit/test_bench_classifier.py
tests/unit/test_composite_scorer.py
tests/unit/test_credibility_validator.py
tests/unit/test_event_dedup.py
tests/unit/test_feed_builder.py
tests/unit/test_keyword_classifier.py
tests/unit/test_llm_classifier.py
tests/unit/test_llm_prompt_delimiters.py
tests/unit/test_mmr_ranker.py
tests/unit/test_variant_collapse.py
```

### A3 — Pipeline, scheduler y backfill

Ola: 1 · Recursos: bd-test

La API importa de aquí `health`, `health_rules` y `scheduler`: sus firmas están congeladas.

Pistas (no son tareas): `scripts/backfill.py` (558), `backfill/extractors.py` (309), `pipeline.py`
(289), `stages/store.py` (266) y `backfill/recovery.py` (251); `test_pipeline.py` tiene 1.406 líneas.
Hay dos caminos de recuperación, `scripts/backfill.py` y `scripts/recover_outage.py`, con piezas en
`src/pipeline/backfill/`: comprobar si los dos siguen vivos.

```pathspec
src/main.py
src/pipeline/
:(exclude)src/pipeline/composite_scorer.py
scripts/backfill.py
scripts/pipeline_healthcheck.py
scripts/recover_outage.py
tests/integration/test_backfill.py
tests/integration/test_pipeline.py
tests/integration/test_pipeline_healthcheck_script.py
tests/unit/test_backfill_extractors.py
tests/unit/test_backfill_infra.py
tests/unit/test_backfill_recovery.py
tests/unit/test_circuit_breaker.py
tests/unit/test_datetime_granularity_guard.py
tests/unit/test_dedup.py
tests/unit/test_health_rules.py
tests/unit/test_main.py
tests/unit/test_pipeline.py
tests/unit/test_pipeline_embedding.py
tests/unit/test_pipeline_health.py
tests/unit/test_pipeline_validation.py
tests/unit/test_recover_outage.py
tests/unit/test_scheduler.py
tests/unit/test_seen_filter.py
tests/unit/test_stage_classify.py
tests/unit/test_stage_extract.py
tests/unit/test_stage_score.py
tests/unit/test_stage_store.py
```

### A4 — API de lectura, RAG y MCP

Ola: 1 · Recursos: bd-test

El MCP va aquí porque es cliente HTTP de esta misma API. `app.py` y `schemas.py` son de N1.

Pistas (no son tareas): `routes/stats.py` (497), `routes/items.py` (414), `routes/admin.py` (311),
`mcp/server.py` (280), `rag/chat.py` (213) y `routes/search.py` (213). `stats.py` e `items.py` tienen
nueve rutas cada uno: mirar si repiten consulta.
`create_access_token` (`auth.py`) no tiene llamadas en `src/`, pero la usan los fixtures de N1.

```pathspec
src/api/
:(exclude)src/api/__init__.py
:(exclude)src/api/app.py
:(exclude)src/api/schemas.py
src/mcp/
src/rag/
tests/integration/test_admin_audit.py
tests/integration/test_api_*.py
tests/integration/test_cache_control.py
tests/integration/test_rag.py
tests/security/test_auth_boundary.py
tests/security/test_input_fuzzing.py
tests/security/test_jwt_manipulation.py
tests/security/test_rate_limiting.py
tests/security/test_sql_injection.py
tests/unit/test_admin_routes.py
tests/unit/test_api_routes.py
tests/unit/test_auth.py
tests/unit/test_chat_route.py
tests/unit/test_chat_service.py
tests/unit/test_embeddings.py
tests/unit/test_error_responses.py
tests/unit/test_item_detail.py
tests/unit/test_items_api.py
tests/unit/test_mcp_client.py
tests/unit/test_mcp_server.py
tests/unit/test_pagination.py
tests/unit/test_ratelimit.py
tests/unit/test_retriever.py
tests/unit/test_search_api.py
tests/unit/test_semantic_search_api.py
tests/unit/test_sources_api.py
tests/unit/test_stats_api.py
tests/unit/test_topics_api.py
tests/unit/test_trend.py
```

### A5 — Frontend

Ola: 1 · Recursos: puerto de `vite preview` (solo `scripts/capture_admin_health.py`)

Dependencias, lockfile y configuración de build son de N2: si borrar un componente deja una
dependencia sin uso, anótala en el PR.

Pistas (no son tareas): `pages/Admin.tsx` (920), `ui/sidebar.tsx` (724), `ui/chart.tsx` (355). Sin
ningún import en `frontend/src`: `components/topic-group.tsx` y, en `components/ui/`, `avatar`,
`breadcrumb`, `checkbox`, `drawer`, `dropdown-menu`, `label`, `scroll-area`, `sidebar`, `sonner`,
`textarea` y `toggle-group` (y en cascada `toggle`, `separator`, `sheet`, `tooltip`,
`hooks/use-mobile.ts`). `assets/react.svg` tampoco se importa. Los e2e del
front Angular se borraron en el PR #29.

```pathspec
frontend/README.md
frontend/index.html
frontend/public/
frontend/src/
scripts/capture_admin_health.py
tests/fixtures/admin_health_sample.json
```

## Ola 2

### N1 — Núcleo, esquema, contratos y shell de la API

Ola: 2 · Recursos: bd-test, cadena de migraciones (`alembic/versions` es lineal)

Lo que importa casi todo el mundo: `src/core`, las interfaces `base.py`, el registro de extractores,
`schemas.py`, `app.py` y los fixtures compartidos.

Pistas (no son tareas): `app.py` (264), `models.py` (213), `config.py` (207), `ssrf.py` (188). Sin
uso fuera de su definición: `jwt_expire_minutes` (`config.py`) y `HealthResponse` (`schemas.py`).
Solo en tests: `is_safe_url` (`ssrf.py`), `VALID_SOURCES` (`models.py`) y `webscraper_max_concurrent`
(`config.py`). Las migraciones ya aplicadas no se reescriben.

```pathspec
alembic.ini
alembic/
src/__init__.py
src/api/__init__.py
src/api/app.py
src/api/schemas.py
src/classifiers/__init__.py
src/classifiers/base.py
src/core/
src/extractors/__init__.py
src/extractors/base.py
src/validators/__init__.py
src/validators/base.py
tests/__init__.py
tests/conftest.py
tests/factories.py
tests/integration/__init__.py
tests/integration/conftest.py
tests/integration/test_alembic_advisory_lock.py
tests/security/__init__.py
tests/security/conftest.py
tests/security/test_body_size.py
tests/security/test_cors.py
tests/security/test_security_headers.py
tests/security/test_ssrf_bypass.py
tests/unit/__init__.py
tests/unit/test_api.py
tests/unit/test_config.py
tests/unit/test_extractors_base.py
tests/unit/test_logging.py
tests/unit/test_models.py
tests/unit/test_request_log.py
tests/unit/test_safe_get.py
tests/unit/test_schemas.py
tests/unit/test_ssrf.py
tests/unit/test_webscraper_config.py
```

### N2 — CI, contenedores, dependencias y docs vivas

Ola: 2 · Recursos: puertos 80, 443 y 5432 si levanta `docker-compose.yml`

Recoge lo que la ola 1 dejó anotado: dependencias sin uso y cambios pendientes de `AGENTS.md`.

Pistas (no son tareas): sin import en `frontend/src` ni en la config de Vite: `@dnd-kit/core`,
`@dnd-kit/modifiers`, `@dnd-kit/sortable`, `@dnd-kit/utilities`, `@radix-ui/react-popover`,
`@tanstack/react-table` y `zod`. `.gitignore` aún nombra el front Angular (`web/`).
`.superpowers/fabrica/config.md` está en `fuera` y no se toca aquí.

```pathspec
.dockerignore
.env.example
.githooks/
.github/
.gitignore
.mcp.json
AGENTS.md
CLAUDE.md
Dockerfile.*
README.md
docker-compose*.yml
docker-entrypoint*.sh
docs/architecture/
docs/contributing/
docs/frontend/
docs/index.md
docs/runbooks/
frontend/.env.example
frontend/.gitignore
frontend/Dockerfile
frontend/bun.lock
frontend/components.json
frontend/eslint.config.js
frontend/nginx.conf
frontend/package.json
frontend/tsconfig*.json
frontend/vite.config.ts
mkdocs.yml
nginx.conf
pyproject.toml
scripts/backup.sh
scripts/health_check.sh
```

## Fuera de toda sección, a propósito

El propio mapa, la licencia y el registro histórico: ADR, planes, specs y
artefactos de fábricas anteriores.

```pathspec fuera
docs/sections.md
.superpowers/
LICENSE
docs/MIGRATION-ai-news-path.md
docs/adr/
docs/milestone-history.md
docs/plans/
docs/superpowers/
```

## Reglas (todas las secciones)

1. Solo tus ficheros. Si el arreglo pide otro, issue enlazada en el PR.
2. Contratos congelados en la ola 1: API pública, esquema (sin
   migraciones), firmas que importa otra sección, sin dependencias nuevas.
   Tocarlos es un Ruling arriba en el PR.
3. Mismo comportamiento: goldens y snapshots no cambian.
4. Bugs fuera de alcance: issue de GitHub (busca duplicadas), enlazada.
5. Commit: declara qué no viste correr.
6. Rama `factory/simplify-<id>-<sha7>`; antes del PR,
   `sections-check <mapa> --rama <id>` sale 0, con la ruta absoluta que
   trae el prompt de la sección.
7. Optimizar se mide: sin cifra de antes y después es simplificación.

## Propio de este repo

- `CLAUDE.md` pide actualizar `AGENTS.md` en cada cambio, y `AGENTS.md` es de N2. En la ola 1 no se
  toca: anota en el PR qué línea queda desfasada y N2 lo recoge.
- Los tests van listados fichero a fichero: uno nuevo en `tests/` sale `fuera:`. Amplía uno de los
  tuyos; si hace falta un fichero nuevo, es un Ruling en el PR y una línea más en este mapa.
- Parece sobrar y no sobra: los imports lazy del registro de extractores, `src/core/ssrf.py` en toda
  URL externa, `SET LOCAL enable_indexscan=off` en el top-k filtrado sobre HNSW, y el reenvío de
  `X-Forwarded-For` en el MCP. No se simplifican.
