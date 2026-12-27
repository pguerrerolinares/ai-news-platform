# Add New Extractor Runbook

## Steps

### 1. Create Extractor File
```bash
# src/extractors/<source_name>.py
```

### 2. Implement BaseExtractor

```python
from __future__ import annotations
import httpx
from src.core.config import get_settings
from src.core.logging import get_logger
from src.extractors._common import record_extraction
from src.extractors.base import BaseExtractor, ExtractedItem

logger = get_logger(__name__)

class SourceNameExtractor(BaseExtractor):
    @property
    def source_name(self) -> str:
        return "source_name"

    async def extract(self, since_hours: int = 24) -> list[ExtractedItem]:
        settings = get_settings()
        items: list[ExtractedItem] = []

        async with httpx.AsyncClient(timeout=30) as client:
            # Fetch from source API
            resp = await client.get("https://api.source.com/...")
            resp.raise_for_status()
            data = resp.json()

        for entry in data:
            items.append(ExtractedItem(
                title=entry["title"],
                source=self.source_name,
                url=entry.get("url"),
                text=entry.get("text"),
                author=entry.get("author"),
                published_at=...,
                score=entry.get("score"),
                metadata={...},
            ))

        items = sorted(items, key=lambda x: x.score or 0, reverse=True)[:settings.max_items_per_source]
        record_extraction(logger, self.source_name, items)  # log line + items_extracted_total
        return items
```

If the URLs come from outside (config or a feed), fetch them with `safe_get` from `src/core/ssrf.py`, not with
`client.get`. RSS-like sources can use `parse_feed` and `parse_feed_date` from `_common.py`; a source that makes
several requests collects their exceptions and calls `raise_if_all_failed`.

### 3. Add Config (if needed)
Add settings to `src/core/config.py`; to `.env.example` only if the value has to be filled in (a key).

### 4. Register in the Extractor Registry
Add an entry to `EXTRACTOR_REGISTRY` in `src/extractors/__init__.py`, mapping the
`source_name` to a `"module:ClassName"` string (imported lazily via `load_extractor`):

```python
EXTRACTOR_REGISTRY: dict[str, str] = {
    # ...
    "source_name": "src.extractors.source_name:SourceNameExtractor",
}
```

The key must match the extractor's `source_name` property and the value used in
`settings.enabled_sources_list`. To enable the source, add it to the
`enabled_sources` default in `src/core/config.py` and to a tier in `src/pipeline/scheduler.py`.

### 5. Write Tests
```bash
# tests/unit/test_<source_name>_extractor.py
```
- Test parsing logic with sample data
- Test error handling (API timeout, bad response)
- Test deduplication and sorting

### 6. Update Documentation
- Add source to `AGENTS.md` file map
- Add to source table in architecture docs

### 7. Risk Classification
New extractors are **Track B** (medium risk). Push directly to main after CI passes.

## Checklist
- [ ] Implements `BaseExtractor` interface
- [ ] Uses `httpx.AsyncClient` (not requests)
- [ ] Raises when every request fails, logs and goes on when only some do, and never touches
      `extractor_errors_total` (`run_extraction` counts it): `tests/unit/test_extractor_contract.py`
- [ ] Respects `max_items_per_source` limit
- [ ] Has unit tests
- [ ] AGENTS.md updated
