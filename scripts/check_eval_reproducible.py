"""Compare two fixture evaluation outputs on every deterministic field (ignores timestamps and timings).

Usage: uv run python scripts/check_eval_reproducible.py reports/fixture-dev .runtime/eval-check-dev
Exit code 0 when identical, 1 with a diff summary otherwise.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

VOLATILE_METRICS = {"server_processing_ms"}
VOLATILE_RESULT_KEYS = {"server_processing_ms", "transcript"}  # transcripts contain random confirmation codes


def deterministic_view(out_dir: Path) -> dict[str, Any]:
    metrics = json.loads((out_dir / "metrics.json").read_text(encoding="utf-8"))
    results = [json.loads(line) for line in (out_dir / "results.jsonl").read_text(encoding="utf-8").splitlines()]
    return {
        "run": {k: v for k, v in metrics["run"].items() if k != "timestamp"},
        "metrics": {k: v for k, v in metrics["metrics"].items() if k not in VOLATILE_METRICS},
        "concurrency": metrics["concurrency"],
        "results": [{k: v for k, v in r.items() if k not in VOLATILE_RESULT_KEYS} for r in results],
    }


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__)
        return 2
    expected, actual = (deterministic_view(Path(p)) for p in argv)
    if expected == actual:
        print(f"reproducible: {argv[0]} == {argv[1]}")
        return 0
    for section in expected:
        if expected[section] != actual.get(section):
            print(f"MISMATCH in {section}")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
