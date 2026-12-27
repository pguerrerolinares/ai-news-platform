"""The same-story rule must keep the precision it was adopted for (ADR-009)."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest

from src.feed.stories import WINDOW, is_same_story

_PAIRS = Path(__file__).resolve().parents[2] / "docs/adr/009-historias/labelled-pairs.tsv"


@pytest.mark.parametrize("sample", ["fit", "holdout"])
def test_rule_keeps_precision_and_recall_on_labelled_pairs(sample: str):
    with _PAIRS.open(encoding="utf-8") as fh:
        rows = csv.DictReader(fh, delimiter="\t", quoting=csv.QUOTE_NONE)
        pairs = [row for row in rows if row["sample"] == sample]

    def weight(rows: list[dict[str, str]]) -> float:
        return sum(float(row["weight"]) for row in rows)

    same = [row for row in pairs if row["final"] == "same"]
    grouped = [
        row
        for row in pairs
        if float(row["days_apart"]) <= WINDOW.days
        and is_same_story(row["title_a"], row["title_b"], float(row["distance_le"]))
    ]
    hits = [row for row in grouped if row["final"] == "same"]

    assert weight(hits) / weight(grouped) >= 0.90
    assert weight(hits) / weight(same) >= 0.45
