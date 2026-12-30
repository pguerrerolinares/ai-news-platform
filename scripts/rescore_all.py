"""Re-score ALL items (or those of one source) with current CompositeScorer thresholds.

Each item is scored as of its ingestion (created_at), like the pipeline did, so running it
twice gives the same values. GitHub items stored without source_created_at come out inflated:
use --source when only one source changed.

Usage:
    python scripts/rescore_all.py [--dry-run] [--batch-size 500] [--source hackernews]
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import func, select, text, true, update

from src.core.database import get_async_session
from src.core.models import NewsItem
from src.pipeline.composite_scorer import CompositeScorer


async def rescore_all(
    dry_run: bool = False, batch_size: int = 500, source: str | None = None
) -> int:
    scorer = CompositeScorer()
    thresholds = scorer._velocity_thresholds
    gh, hn, hf = thresholds["github"], thresholds["hackernews"], thresholds["huggingface"]
    print(f"Thresholds: gh={gh}, hn={hn}, hf={hf}")

    selected = NewsItem.source == source if source else true()

    async with get_async_session() as session:
        count_result = await session.execute(select(func.count(NewsItem.id)).where(selected))
        total = count_result.scalar_one()
        print(f"Re-scoring {total} items...")

        offset = 0
        updated = 0
        while offset < total:
            result = await session.execute(
                select(NewsItem)
                .where(selected)
                # id breaks ties: items stored in one transaction share created_at
                .order_by(NewsItem.created_at, NewsItem.id)
                .limit(batch_size)
                .offset(offset)
            )
            items = result.scalars().all()
            if not items:
                break

            for item in items:
                new_score = scorer.score_newsitem(item, now=item.created_at)
                if not dry_run:
                    await session.execute(
                        update(NewsItem)
                        .where(NewsItem.id == item.id)
                        .values(composite_score=new_score)
                    )

            if not dry_run:
                await session.commit()

            updated += len(items)
            offset += batch_size
            print(f"  [{updated}/{total}] processed", flush=True)

            if dry_run and updated >= batch_size:
                for item in items[:3]:
                    score = scorer.score_newsitem(item, now=item.created_at)
                    old = "NULL" if item.composite_score is None else f"{item.composite_score:.4f}"
                    title = item.title[:60]
                    print(f"    {item.source:15s}" f" | old={old} -> new={score:.4f}" f" | {title}")
                break

        print(f"\nDone. {'Would update' if dry_run else 'Updated'} {updated} items.")

        if not dry_run:
            r = await session.execute(
                text(
                    "SELECT source, count(*), avg(composite_score),"
                    " min(composite_score), max(composite_score)"
                    " FROM news_items WHERE composite_score IS NOT NULL"
                    " GROUP BY source ORDER BY avg(composite_score) DESC"
                )
            )
            print("\nNew distribution:")
            for src, cnt, avg, mn, mx in r.all():
                print(f"  {src:15s} count={cnt:5d}" f" avg={avg:.4f} min={mn:.4f} max={mx:.4f}")

    return updated


def main() -> None:
    parser = argparse.ArgumentParser(description="Re-score ALL items with current thresholds")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--batch-size", type=int, default=500)
    parser.add_argument("--source", help="Only items of this source, e.g. hackernews")
    args = parser.parse_args()
    if args.batch_size < 1:
        parser.error("--batch-size must be at least 1")
    asyncio.run(rescore_all(dry_run=args.dry_run, batch_size=args.batch_size, source=args.source))


if __name__ == "__main__":
    main()
