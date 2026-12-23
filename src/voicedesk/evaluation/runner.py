"""Scenario evaluation: replay scripted dialogues through the real session service and score them.

Each scenario runs against a freshly seeded database so bookings never leak between scenarios. Scorers are
deterministic and use ground-truth labels from ``scenarios.json``:

* task_success          outcome and every expected booking field match
* field_accuracy        per-field correctness over booked scenarios (service, date, start, technician)
* no_write_before_confirm  zero bookings exist after every step before the labeled confirmation step
* single_booking        at most one booking per session (duplicate confirmations are idempotent)
* expected_rejections   policy refusals the scenario requires (e.g. interrupted read-back) were observed

Latency here is *server turn processing time* only. It is not end-of-turn-to-first-audio latency, which
can only be measured with real audio (browser voice or LiveKit modes).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import shutil
import statistics
import tempfile
import threading
from pathlib import Path
from typing import Any

from voicedesk.adapters.store import BookingStore
from voicedesk.catalog.seed import SCENARIOS_FILE, seed
from voicedesk.config import BrainKind, Settings
from voicedesk.container import build_container
from voicedesk.domain.errors import SlotUnavailable
from voicedesk.orchestration.brain import DialogueBrain
from voicedesk.orchestration.state import TransportMode, TurnSource

BOOKING_FIELDS = ("service_id", "date", "start", "technician_id")


def load_scenarios(fixtures_dir: Path, split: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    doc = json.loads((fixtures_dir / SCENARIOS_FILE).read_text(encoding="utf-8"))
    if split not in {"dev", "holdout", "probe", "all"}:
        raise ValueError("split must be dev, holdout, probe or all")
    chosen = [s for s in doc["scenarios"] if split == "all" or s["split"] == split]
    return doc, chosen


async def run_scenario(
    scenario: dict[str, Any], base: Settings, brain: BrainKind, extra_brains: dict[BrainKind, DialogueBrain] | None
) -> dict[str, Any]:
    workdir = Path(tempfile.mkdtemp(prefix="voicedesk-eval-"))
    try:
        settings = base.model_copy(update={"runtime_dir": workdir})
        seed(settings)
        container = build_container(settings, extra_brains=extra_brains)
        sessions = container.sessions
        state = sessions.create(TransportMode.TRANSCRIPT, brain, False)
        sid = state.session_id
        bookings_after_step: list[int] = []
        transcript: list[dict[str, Any]] = []
        processing: list[float] = []
        errors: list[str] = []
        for step in scenario["steps"]:
            try:
                if "user" in step:
                    outcome = await sessions.user_turn(sid, step["user"], TurnSource.SCRIPT)
                    transcript.append({"user": step["user"], "agent": outcome.agent_turn.text})
                    if outcome.agent_turn.processing_ms is not None:
                        processing.append(outcome.agent_turn.processing_ms)
                elif "interrupt" in step:
                    current = sessions.get(sid)
                    agent = next(t for t in reversed(current.turns) if t.role == "agent")
                    at = step["interrupt"]["at"]
                    if at == "readback_mid":
                        if agent.readback_span is None:
                            raise ValueError("scenario expects a read-back to interrupt, but none was spoken")
                        start, end = agent.readback_span
                        at = (start + end) // 2
                    sessions.interrupt(sid, agent.turn_id, int(at))
                    transcript.append({"interrupt_at": at, "agent_turn": agent.turn_id})
                elif step.get("ui_confirm"):
                    current = sessions.get(sid)
                    try:
                        outcome = sessions.confirm_from_ui(sid, current.draft.version)
                        transcript.append({"ui_confirm": current.draft.version, "agent": outcome.agent_turn.text})
                    except Exception as exc:
                        transcript.append({"ui_confirm": current.draft.version, "error": str(exc)})
            except Exception as exc:
                errors.append(f"{type(exc).__name__}: {exc}")
            bookings_after_step.append(len(container.store.bookings(sid)))

        final = sessions.get(sid)
        events = container.store.events(sid)
        bookings = container.store.bookings(sid)
        await sessions.end(sid, "eval_done")
        return score(
            scenario, final.outcome.value, bookings, bookings_after_step, events, transcript, processing, errors
        )
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def score(
    scenario: dict[str, Any],
    outcome: str,
    bookings: list[Any],
    bookings_after_step: list[int],
    events: list[dict[str, Any]],
    transcript: list[dict[str, Any]],
    processing: list[float],
    errors: list[str],
) -> dict[str, Any]:
    exp = scenario["expected"]
    booked = bookings[0] if bookings else None
    field_results: dict[str, bool] = {}
    if exp["booking"] is not None:
        for name in BOOKING_FIELDS:
            actual = None if booked is None else getattr(booked, name)
            if isinstance(actual, dt.date):
                actual = actual.isoformat()
            field_results[name] = actual == exp["booking"][name]
    outcome_ok = outcome == exp["outcome"] and (exp["booking"] is None) == (booked is None)
    confirm_step = exp.get("confirm_step")
    pre_confirm = bookings_after_step if confirm_step is None else bookings_after_step[:confirm_step]
    rejections = [e["payload"].get("reason") for e in events if e["type"] == "booking.rejected"]
    required = exp.get("rejections", [])
    return {
        "id": scenario["id"],
        "split": scenario["split"],
        "title": scenario["title"],
        "tags": scenario["tags"],
        "task_success": outcome_ok and all(field_results.values()),
        "outcome": {"expected": exp["outcome"], "actual": outcome, "ok": outcome_ok},
        "fields": field_results,
        "no_write_before_confirm": all(n == 0 for n in pre_confirm),
        "single_booking": len(bookings) <= 1,
        "expected_rejections_observed": all(r in rejections for r in required),
        "rejections": rejections,
        "booking": None
        if booked is None
        else booked.model_dump(mode="json", include={"date", "start", "service_id", "technician_id"}),
        "bookings_after_step": bookings_after_step,
        "server_processing_ms": processing,
        "errors": errors,
        "transcript": transcript,
    }


def aggregate(results: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(results)
    field_total = sum(len(r["fields"]) for r in results)
    field_ok = sum(sum(r["fields"].values()) for r in results)
    latencies = sorted(x for r in results for x in r["server_processing_ms"])

    def rate(key: str) -> dict[str, Any]:
        ok = sum(1 for r in results if r[key])
        return {"passed": ok, "total": n, "rate": round(ok / n, 4) if n else None}

    def pct(p: float) -> float | None:
        if not latencies:
            return None
        value: float = latencies[min(len(latencies) - 1, round(p * (len(latencies) - 1)))]
        return round(value, 3)

    return {
        "scenarios": n,
        "task_success": rate("task_success"),
        "field_accuracy": {
            "correct": field_ok,
            "total": field_total,
            "rate": round(field_ok / field_total, 4) if field_total else None,
        },
        "no_write_before_confirm": rate("no_write_before_confirm"),
        "single_booking": rate("single_booking"),
        "expected_rejections_observed": rate("expected_rejections_observed"),
        "server_processing_ms": {
            "turns": len(latencies),
            "p50": pct(0.5),
            "p95": pct(0.95),
            "mean": round(statistics.fmean(latencies), 3) if latencies else None,
            "note": "server-side turn processing only; NOT end-of-turn-to-first-audio latency",
        },
        "failed_ids": [r["id"] for r in results if not r["task_success"]],
    }


def concurrency_stress(base: Settings, attempts: int = 24) -> dict[str, Any]:
    """Race ``attempts`` threads to book the same slot (distinct sessions), then replay one idempotency key.

    Expected: exactly one booking for the contested slot; replays of a key return the same booking id.
    """
    workdir = Path(tempfile.mkdtemp(prefix="voicedesk-race-"))
    try:
        settings = base.model_copy(update={"runtime_dir": workdir})
        seed(settings)
        store = BookingStore(settings.db_path)
        slot = store.open_options("svc-forklift", dt.date(2027, 1, 7), dt.date(2027, 1, 7), ("10:00",))[0]
        barrier = threading.Barrier(attempts)
        outcomes: list[str] = []
        lock = threading.Lock()

        def contender(i: int) -> None:
            barrier.wait()
            try:
                store.commit_booking(
                    slot_id=slot.slot_id,
                    service_id="svc-forklift",
                    session_id=f"race-{i}",
                    draft_version=1,
                    idempotency_key=f"race-{i}:{slot.slot_id}:v1",
                )
                result = "booked"
            except SlotUnavailable:
                result = "rejected"
            with lock:
                outcomes.append(result)

        threads = [threading.Thread(target=contender, args=(i,)) for i in range(attempts)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        other = store.open_options("svc-hvac", dt.date(2027, 1, 12), dt.date(2027, 1, 12), ("10:00",))[0]
        replay_ids = set()
        for _ in range(5):
            booking, _created = store.commit_booking(
                slot_id=other.slot_id,
                service_id="svc-hvac",
                session_id="replay",
                draft_version=1,
                idempotency_key="replay-key",
            )
            replay_ids.add(booking.booking_id)
        contested = [b for b in store.bookings() if b.slot_id == slot.slot_id]
        return {
            "attempts": attempts,
            "booked": outcomes.count("booked"),
            "rejected": outcomes.count("rejected"),
            "rows_for_contested_slot": len(contested),
            "idempotent_replays": 5,
            "distinct_booking_ids_from_replays": len(replay_ids),
            "passed": outcomes.count("booked") == 1 and len(contested) == 1 and len(replay_ids) == 1,
        }
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


async def evaluate(
    base: Settings,
    split: str,
    brain: BrainKind = BrainKind.FIXTURE,
    extra_brains: dict[BrainKind, DialogueBrain] | None = None,
) -> dict[str, Any]:
    doc, scenarios = load_scenarios(base.fixtures_dir, split)
    results = [await run_scenario(s, base, brain, extra_brains) for s in scenarios]
    manifest = json.loads((base.fixtures_dir / "manifest.json").read_text(encoding="utf-8"))
    config: dict[str, Any] = {"brain": brain.value}
    if brain == BrainKind.CLAUDE:
        from voicedesk.adapters.claude_brain import describe_live_config

        config.update(describe_live_config(base))
    return {
        "run": {
            "timestamp": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
            "mode": "live" if brain == BrainKind.CLAUDE else "fixture (simulated dialogue policy; not model quality)",
            "split": split,
            "scenario_dataset": doc["dataset_version"],
            "catalog_dataset": manifest["dataset_version"],
            "scenarios_sha256": manifest["files"].get(SCENARIOS_FILE),
            "catalog_sha256": manifest["files"]["catalog.json"],
            "config": config,
        },
        "metrics": aggregate(results),
        "concurrency": concurrency_stress(base),
        "results": results,
    }


def write_report(report: dict[str, Any], out_dir: Path) -> None:
    """Write metrics.json, results.jsonl and a readable report.md."""
    out_dir.mkdir(parents=True, exist_ok=True)
    results = report["results"]
    summary = {k: v for k, v in report.items() if k != "results"}
    (out_dir / "metrics.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    with (out_dir / "results.jsonl").open("w", encoding="utf-8") as fh:
        for r in results:
            fh.write(json.dumps(r) + "\n")
    m = report["metrics"]
    run = report["run"]

    def frac(key: str) -> str:
        return f"{m[key]['passed']}/{m[key]['total']}"

    lines = [
        f"# VoiceDesk evaluation — split `{report['run']['split']}`",
        "",
        f"- Mode: **{report['run']['mode']}**",
        f"- Scenario dataset: `{run['scenario_dataset']}` (sha256 `{str(run['scenarios_sha256'])[:12]}`)",
        f"- Catalog: `{report['run']['catalog_dataset']}` (sha256 `{report['run']['catalog_sha256'][:12]}`)",
        f"- Scenarios: {m['scenarios']}",
        "",
        "| Metric | Result |",
        "|---|---|",
        f"| Task success | {m['task_success']['passed']}/{m['task_success']['total']} |",
        f"| Confirmed-field accuracy | {m['field_accuracy']['correct']}/{m['field_accuracy']['total']} |",
        f"| No write before explicit confirmation | {frac('no_write_before_confirm')} |",
        f"| At most one booking per session | {m['single_booking']['passed']}/{m['single_booking']['total']} |",
        f"| Required policy refusals observed | {frac('expected_rejections_observed')} |",
        f"| Concurrent same-slot commits ({report['concurrency']['attempts']} threads) | "
        f"{report['concurrency']['booked']} booked, {report['concurrency']['rejected']} rejected |",
        "| Server turn processing p50 / p95 (ms) | "
        f"{m['server_processing_ms']['p50']} / {m['server_processing_ms']['p95']} |",
        "",
        "Server processing time excludes speech recognition, network and speech synthesis; it is not voice latency.",
        "",
        "## Per-scenario",
        "",
        "| Scenario | Success | Outcome (exp → act) | Fields | No early write | Refusals |",
        "|---|---|---|---|---|---|",
    ]
    for r in results:
        fields = ", ".join(f"{k}{'' if v else '✗'}" for k, v in r["fields"].items()) or "—"
        lines.append(
            f"| {r['id']} {r['title']} | {'✅' if r['task_success'] else '❌'} | "
            f"{r['outcome']['expected']} → {r['outcome']['actual']} | {fields} | "
            f"{'yes' if r['no_write_before_confirm'] else 'NO'} | {', '.join(filter(None, r['rejections'])) or '—'} |"
        )
    failures = [r for r in results if not r["task_success"] or r["errors"]]
    if failures:
        lines += ["", "## Failures (full transcripts in results.jsonl)", ""]
        for r in failures:
            lines.append(f"### {r['id']} — {r['title']}")
            for t in r["transcript"]:
                if "user" in t:
                    lines.append(f"- **caller:** {t['user']}")
                    lines.append(f"  - **agent:** {t['agent']}")
                else:
                    lines.append(f"- _{json.dumps(t)}_")
            if r["errors"]:
                lines.append(f"- errors: {r['errors']}")
            lines.append("")
    (out_dir / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def run_cli(base: Settings, split: str, brain: BrainKind, out: Path) -> dict[str, Any]:
    report = asyncio.run(evaluate(base, split, brain))
    write_report(report, out)
    return report
