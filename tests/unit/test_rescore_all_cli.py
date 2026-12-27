from __future__ import annotations

import sys
from unittest.mock import AsyncMock

import pytest

from scripts import rescore_all


@pytest.mark.parametrize("batch_size", ["0", "-1"])
def test_rescore_all_rejects_nonpositive_batch_sizes(batch_size, monkeypatch, capsys):
    rescore = AsyncMock()
    monkeypatch.setattr(rescore_all, "rescore_all", rescore)
    monkeypatch.setattr(sys, "argv", ["rescore_all.py", "--batch-size", batch_size])

    with pytest.raises(SystemExit) as exc_info:
        rescore_all.main()

    assert exc_info.value.code == 2
    assert "--batch-size must be at least 1" in capsys.readouterr().err
    rescore.assert_not_called()


@pytest.mark.parametrize(("batch_args", "expected"), [([], 500), (["--batch-size", "1"], 1)])
def test_rescore_all_passes_valid_batch_sizes_to_rescorer(batch_args, expected, monkeypatch):
    rescore = AsyncMock()
    monkeypatch.setattr(rescore_all, "rescore_all", rescore)
    monkeypatch.setattr(
        sys, "argv", ["rescore_all.py", "--dry-run", "--source", "hackernews", *batch_args]
    )

    rescore_all.main()

    rescore.assert_awaited_once_with(dry_run=True, batch_size=expected, source="hackernews")
