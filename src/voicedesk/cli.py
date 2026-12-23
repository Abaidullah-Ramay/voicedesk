"""Command-line entry point: ``voicedesk seed | api | eval | worker``."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from voicedesk.config import BrainKind, get_settings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="voicedesk", description="VoiceDesk real-time voice booking assistant")
    sub = parser.add_subparsers(dest="command", required=True)

    p_seed = sub.add_parser("seed", help="verify fixtures and (re)build the local SQLite database")
    p_seed.add_argument("--regenerate", action="store_true", help="rewrite catalog.json and manifest.json")

    p_api = sub.add_parser("api", help="serve the HTTP API")
    p_api.add_argument("--host", default=None)
    p_api.add_argument("--port", type=int, default=None)

    p_eval = sub.add_parser("eval", help="run scenario evaluation")
    p_eval.add_argument("--split", choices=["dev", "holdout", "probe", "all"], default="dev")
    p_eval.add_argument("--brain", choices=[b.value for b in BrainKind], default=BrainKind.FIXTURE.value)
    p_eval.add_argument("--out", type=Path, default=None, help="output dir (default reports/<brain>-<split>)")

    p_worker = sub.add_parser("worker", help="run the LiveKit Agents worker (needs the 'livekit' extra)")
    p_worker.add_argument("worker_args", nargs=argparse.REMAINDER, help="passed to the LiveKit CLI, e.g. dev")

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = get_settings()

    if args.command == "seed":
        from voicedesk.catalog.seed import seed

        report = seed(settings, regenerate=args.regenerate)
        print(
            f"seeded {report.dataset_version}: {report.slots} slots ({report.open_slots} open) "
            f"catalog sha256 {report.catalog_sha256[:12]} scenarios sha256 {(report.scenarios_sha256 or '-')[:12]} "
            f"-> {report.db_path}"
        )
        return 0

    if args.command == "api":
        import uvicorn

        from voicedesk.api.app import create_app

        uvicorn.run(
            create_app(settings=settings), host=args.host or settings.api_host, port=args.port or settings.api_port
        )
        return 0

    if args.command == "eval":
        from voicedesk.evaluation.runner import run_cli

        brain = BrainKind(args.brain)
        if brain == BrainKind.CLAUDE and settings.anthropic_api_key is None:
            print("live evaluation needs ANTHROPIC_API_KEY (it calls the paid Anthropic API)", file=sys.stderr)
            return 2
        out = args.out or Path("reports") / f"{brain.value}-{args.split}"
        eval_report = run_cli(settings, args.split, brain, out)
        summary = {
            "out": str(out),
            **eval_report["metrics"],
            "concurrency_passed": eval_report["concurrency"]["passed"],
        }
        print(json.dumps(summary, indent=2))
        return 0

    if args.command == "worker":
        worker_args = args.worker_args or ["dev"]
        if worker_args[0] in {"dev", "start", "connect"} and not settings.livekit_configured:
            print(
                "the LiveKit worker needs LIVEKIT_URL, LIVEKIT_API_KEY and LIVEKIT_API_SECRET (env or .env)",
                file=sys.stderr,
            )
            return 2
        from voicedesk.voice.livekit_worker import run

        run(worker_args, settings)
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
