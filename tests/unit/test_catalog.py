import json
import shutil
from pathlib import Path

import pytest

from voicedesk.catalog.generator import FORCED_FULL_DAYS, canonical_json, generate_catalog
from voicedesk.catalog.seed import FixtureDrift, verify_fixtures
from voicedesk.config import PROJECT_ROOT

FIXTURES = PROJECT_ROOT / "data" / "fixtures"


def test_generator_is_deterministic_and_matches_committed_file() -> None:
    assert canonical_json(generate_catalog()) == canonical_json(generate_catalog())
    assert (FIXTURES / "catalog.json").read_text(encoding="utf-8") == canonical_json(generate_catalog())


def test_catalog_shape() -> None:
    catalog = generate_catalog()
    assert len(catalog["services"]) == 5 and len(catalog["technicians"]) == 3
    dates = {s["date"] for s in catalog["slots"]}
    assert min(dates) == "2027-01-04" and max(dates) <= "2027-02-02"
    assert len(catalog["slots"]) == len(dates) * 3 * 4  # weekdays x technicians x windows
    assert len({s["slot_id"] for s in catalog["slots"]}) == len(catalog["slots"])
    for date, tech in FORCED_FULL_DAYS:
        assert all(
            s["status"] == "external" for s in catalog["slots"] if (s["date"], s["technician_id"]) == (date, tech)
        )


def test_scenarios_are_split_and_labelled() -> None:
    doc = json.loads((FIXTURES / "scenarios.json").read_text(encoding="utf-8"))
    splits = [s["split"] for s in doc["scenarios"]]
    assert splits.count("dev") == 10 and splits.count("holdout") == 5
    assert len({s["id"] for s in doc["scenarios"]}) == len(doc["scenarios"])
    for scenario in doc["scenarios"]:
        exp = scenario["expected"]
        assert exp["outcome"] in {"booked", "cancelled", "none"}
        assert (exp["booking"] is None) == (exp["outcome"] != "booked")


def test_drift_is_detected(tmp_path: Path) -> None:
    copy = tmp_path / "fixtures"
    shutil.copytree(FIXTURES, copy)
    verify_fixtures(copy)
    scenarios = copy / "scenarios.json"
    scenarios.write_text(scenarios.read_text(encoding="utf-8").replace("Yes.", "Yes!"), encoding="utf-8")
    with pytest.raises(FixtureDrift):
        verify_fixtures(copy)
