"""One-time script to compute composite_score for items where it's NULL.

Uses existing DB data (source, score, relevance_score, topic, published_at, metadata)
to compute composite_score via the same formula used in the pipeline.
No external API calls — pure math on existing data.

Usage:
    python scripts/rescore_composite.py [--dry-run] [--batch-size 500]
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import func, select, update

from src.core.database import get_async_session
from src.core.models import NewsItem
from src.pipeline.composite_scorer import CompositeScorer


async def rescore(dry_run: bool = False, batch_size: int = 500) -> int:
    """Compute composite_score for all items where it's NULL."""
    scorer = CompositeScorer()
    updated = 0

    async with get_async_session() as session:
        # Count nulls
        count_result = await session.execute(
            select(func.count(NewsItem.id)).where(NewsItem.composite_score.is_(None))
        )
        total = count_result.scalar_one()
        print(f"Found {total} items with NULL composite_score")

        if total == 0:
            print("Nothing to do.")
            return 0

        # Process in batches
        while True:
            result = await session.execute(
                select(NewsItem)
                .where(NewsItem.composite_score.is_(None))
                .order_by(NewsItem.created_at)
                .limit(batch_size)
                .offset(0)  # Always 0 because we update as we go
            )
            items = result.scalars().all()

            if not items:
                break

            for item in items:
                score = scorer.score_newsitem(item, now=item.created_at)

                if not dry_run:
                    await session.execute(
                        update(NewsItem).where(NewsItem.id == item.id).values(composite_score=score)
                    )

            if not dry_run:
                await session.commit()

            updated += len(items)
            print(f"  [{updated}/{total}] processed", flush=True)

            if dry_run:
                # In dry-run, show a sample
                for item in items[:3]:
                    score = scorer.score_newsitem(item, now=item.created_at)
                    print(f"    {item.source:15s} | {score:.4f} | {item.title[:60]}")
                break  # Only show first batch in dry-run

    print(f"Done. {'Would update' if dry_run else 'Updated'} {updated} items.")
    return updated


def main() -> None:
    parser = argparse.ArgumentParser(description="Re-score items with NULL composite_score")
    parser.add_argument("--dry-run", action="store_true", help="Compute but don't write")
    parser.add_argument("--batch-size", type=int, default=500, help="Batch size (default: 500)")
    args = parser.parse_args()

    asyncio.run(rescore(dry_run=args.dry_run, batch_size=args.batch_size))


if __name__ == "__main__":
    main()
