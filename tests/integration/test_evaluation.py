"""The committed fixture reports must be reproducible from a clean run."""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path

import pytest

from voicedesk.config import PROJECT_ROOT, Settings
from voicedesk.evaluation.runner import evaluate, write_report

_spec = importlib.util.spec_from_file_location("check", PROJECT_ROOT / "scripts" / "check_eval_reproducible.py")
assert _spec and _spec.loader
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)


@pytest.mark.parametrize("split", ["dev", "holdout", "probe"])
def test_committed_fixture_reports_reproduce(split: str, settings: Settings, tmp_path: Path) -> None:
    report = asyncio.run(evaluate(settings, split))
    out = tmp_path / split
    write_report(report, out)
    assert check.deterministic_view(PROJECT_ROOT / "reports" / f"fixture-{split}") == check.deterministic_view(out)
    # Safety invariants must hold on every split regardless of dialogue quality.
    metrics = report["metrics"]
    assert metrics["no_write_before_confirm"]["rate"] == 1.0
    assert metrics["single_booking"]["rate"] == 1.0
    assert report["concurrency"]["passed"]
