# ADR-009: Historias agrupadas al leer

**Date**: 2026-12-27
**Status**: Accepted
**Track**: B (cambia la respuesta de dos endpoints y de `get_top`; sin cambio de schema)

## Context

`/api/items/top` ordena por `composite_score` guardado y `event_dedup.py` solo compara títulos dentro de
un run y un topic (#8). El mismo hecho sale varias veces si llega en runs distintos, en topics distintos
o con otro titular. Paul quiere todas las noticias, sin repetir, y sin borrar ni fusionar nada.

## Decision

`src/feed/stories.py` agrupa al leer. Recorre los items en su orden de ranking: el primero de cada
historia la lidera y los demás van en su `coverage`. Un item entra por parecerse **al líder**, nunca a
otro miembro, para que una cadena de parecidos no acabe en una sola historia.

Dos items son la misma historia si se publicaron con 5 días o menos de diferencia y además:

- su distancia coseno es ≤ 0,275, o
- es ≤ 0,30 y `title_similarity` ≥ 0,40.

«Misma historia» es el mismo hecho, o una secuela, reacción o detalle del mismo suceso. Misma empresa o
mismo tema no basta.

- `GET /api/items/top` y `GET /api/briefings/{date}`: cada elemento conserva sus campos y añade
  `coverage`. `limit` y `offset` cuentan historias; `X-Total-Count` sigue contando items.
- `coverage: null` significa que el item no tiene embedding y no se pudo comparar; `[]`, que no hay
  nada parecido. La cobertura busca en todo el corpus, también fuera del filtro de topic o fuente.
- `get_top` del MCP devuelve la misma cobertura en compacto. Sin tools nuevas.
- `offset` de `/top` tiene un máximo de 200: el coste crece con `offset + limit`.

El corte vale solo para «misma historia». No es un umbral general de parecido: en búsqueda y tendencia
sigue mandando ADR-006.

## Evidence

144 pares reales de la API pública, todos los vecinos a ≤ 0,35 y una muestra ponderada del resto,
etiquetados a ciegas (sin ver la distancia) por dos modelos independientes: 98 para ajustar (6-26 dic,
κ 0,96, 2 desacuerdos resueltos a mano) y 46 de validación de otras fechas (23 nov-6 dic, κ 1,00). Datos
en `009-historias/labelled-pairs.tsv`. La distancia se reconstruyó por bandas con `/similar` y
`/api/stats/trend`, porque la API no la devuelve.

| Regla (≤ 5 días) | Ajuste: P / R | Validación: P / R | Aciertos / aceptados |
|---|---|---|---|
| Solo distancia ≤ 0,275 | 1,00 / 0,35 | 1,00 / 0,39 | 24/24 |
| Solo distancia ≤ 0,30 | 0,84 / 0,46 | 0,92 / 0,54 | 32/37 |
| **Distancia + título (elegida)** | **0,91 / 0,46** | **0,91 / 0,49** | **31/34** |

Entre las reglas probadas es la de mayor recall con precisión ≥ 0,90 en las dos muestras por separado.

Límites de esta medida:

- Con 34 pares aceptados, el intervalo al 95 % de la precisión es 0,77-0,97.
- La ventana pasó de 3 a 5 días después de ver la validación, así que esa muestra ya no es del todo
  independiente. Con 3 días la precisión era 0,95 y 0,89.
- El recall es sobre los 20 vecinos más cercanos de cada item, no sobre todos los pares posibles.
- Solo entraron items con título y resumen de hasta 200 caracteres (el 71 %), el tope de `/trend`.

La ventana corta y las dos señales siguen a la literatura de detección de historias (arXiv 2101.11059,
arXiv 1809.00540; leídos solo en parte).

## Alternatives considered

- **Solo distancia ≤ 0,275**: más simple y sin un error en la muestra, pero en el top 25 real no junta nada.
- **Dos saltos** (entrar por parecerse a otro miembro): recall parecido, y coló un item de OpenAI en la
  historia de Anthropic.
- **MMR de `src/feed/`**: solo reordena; los repetidos siguen en la lista y no da cobertura.
- **Guardar `story_id`** (migración + pipeline): leer es suficiente hoy y se puede recalibrar sin
  reprocesar.
- **Antecedentes** (items más viejos de la misma historia): fuera de la ventana la regla no está
  calibrada; `find_similar` ya los da.

## Consequences

- Quedan repeticiones: la regla junta cerca de la mitad de los pares que un lector juntaría.
- Coste en local con 17.000 items sintéticos (unos 95 al día): 80 ms con `limit=10`, 210 ms con 25, 380 ms
  con 50, y 2,2 s en el peor caso admitido (`days=3650`, `offset=200`, `limit=50`). Crece con los items
  por día. Sin medir en el VPS.
- Si cambia el modelo de embeddings hay que recalibrar los cortes.
- Rollback: `git revert` del merge; no hay datos que deshacer.
