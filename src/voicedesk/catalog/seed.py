"""Seed command: verify the committed fixtures against the generator + manifest, then build the SQLite DB.

``data/fixtures/catalog.json`` is generated (and must match the generator byte-for-byte);
``data/fixtures/scenarios.json`` is hand-authored evaluation data, protected by its manifest hash.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from voicedesk.adapters.store import BookingStore
from voicedesk.catalog.generator import DATASET_VERSION, SEED, canonical_json, generate_catalog, sha256_file
from voicedesk.config import Settings

CATALOG_FILE = "catalog.json"
SCENARIOS_FILE = "scenarios.json"
MANIFEST_FILE = "manifest.json"


class FixtureDrift(RuntimeError):
    """Committed fixture files no longer match the generator or the manifest."""


@dataclass
class SeedReport:
    dataset_version: str
    catalog_sha256: str
    scenarios_sha256: str | None
    slots: int
    open_slots: int
    db_path: Path


def write_fixtures(fixtures_dir: Path) -> None:
    """Regenerate catalog.json and refresh the manifest (use after an intentional generator/scenario change)."""
    fixtures_dir.mkdir(parents=True, exist_ok=True)
    (fixtures_dir / CATALOG_FILE).write_text(canonical_json(generate_catalog()), encoding="utf-8")
    files = {CATALOG_FILE: sha256_file(fixtures_dir / CATALOG_FILE)}
    if (fixtures_dir / SCENARIOS_FILE).exists():
        files[SCENARIOS_FILE] = sha256_file(fixtures_dir / SCENARIOS_FILE)
    manifest = {"dataset_version": DATASET_VERSION, "seed": SEED, "fictional": True, "files": files}
    (fixtures_dir / MANIFEST_FILE).write_text(canonical_json(manifest), encoding="utf-8")


def verify_fixtures(fixtures_dir: Path) -> dict[str, Any]:
    """Raise ``FixtureDrift`` unless the catalog matches the generator and every file matches the manifest."""
    catalog_path = fixtures_dir / CATALOG_FILE
    manifest_path = fixtures_dir / MANIFEST_FILE
    if not catalog_path.exists() or not manifest_path.exists():
        raise FixtureDrift(f"missing fixtures in {fixtures_dir}; run `voicedesk seed --regenerate`")
    if catalog_path.read_text(encoding="utf-8") != canonical_json(generate_catalog()):
        raise FixtureDrift("catalog.json differs from the generator output; run `voicedesk seed --regenerate`")
    manifest: dict[str, Any] = json.loads(manifest_path.read_text(encoding="utf-8"))
    for name, expected in manifest["files"].items():
        actual = sha256_file(fixtures_dir / name)
        if actual != expected:
            raise FixtureDrift(f"{name} hash {actual[:12]} != manifest {expected[:12]}")
    return manifest


def seed(settings: Settings, *, regenerate: bool = False) -> SeedReport:
    fixtures = settings.fixtures_dir
    if regenerate:
        write_fixtures(fixtures)
    manifest = verify_fixtures(fixtures)
    catalog = json.loads((fixtures / CATALOG_FILE).read_text(encoding="utf-8"))
    store = BookingStore(settings.db_path)
    store.initialize(catalog, manifest["files"][CATALOG_FILE])
    return SeedReport(
        dataset_version=catalog["dataset_version"],
        catalog_sha256=manifest["files"][CATALOG_FILE],
        scenarios_sha256=manifest["files"].get(SCENARIOS_FILE),
        slots=len(catalog["slots"]),
        open_slots=sum(1 for s in catalog["slots"] if s["status"] == "open"),
        db_path=settings.db_path,
    )
