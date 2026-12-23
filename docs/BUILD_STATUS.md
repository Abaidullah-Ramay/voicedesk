# Build status — VoiceDesk

Living record of the plan, decisions, checkpoints and *actual* verification results. Updated every milestone.

## Plan (milestones)

- [x] M1 Scope & design — guides read; packages verified against installed sources (see Decisions).
- [x] M2 Foundations — uv project, config, SQLite store, deterministic seed + manifest hash, data tests.
- [x] M3 Vertical slice — transcript session → fixture dialogue policy → tools → draft → read-back → confirm → transactional commit; API + UI.
- [x] M4 Core — Claude live brain (bounded tool loop), interruptions/barge-in, browser voice mode, LiveKit worker + token minting, latency instrumentation, polished UI. *Live Claude/LiveKit runs pending credentials + approval.*
- [x] M5 Evaluation — 15 scenarios (dev 10 / holdout 5) + 6 post-freeze probe, deterministic scorers, concurrency stress, report.
- [x] M6 Delivery — lint/format/types/tests/e2e, Docker/Compose, CI, README, CASE_STUDY, DEPLOYMENT, EVALUATION_REPORT, final review. *Pushed to github.com/Abaidullah-Ramay/voicedesk (public) on 2026-12-23; not deployed.*

## Architecture decisions (ADR-lite)

| # | Decision | Why / trade-off |
|---|---|---|
| D1 | **One dialogue engine, three transports**: transcript (typed), browser voice (Web Speech API STT + `speechSynthesis` TTS), LiveKit Agents worker (server STT/TTS). | All transports hit the same session/tool/policy code, so the booking invariants are tested once and hold everywhere. |
| D2 | **LiveKit worker delegates dialogue to the API** via `Agent.on_user_turn_completed` → `POST /turns` → `session.say(reply)` → `raise StopResponse`. No LLM is configured inside LiveKit. | Verified in `livekit-agents` 1.9.7 source: the hook runs before the "no LLM → skip reply" branch. Keeps booking tools server-side only; LiveKit owns VAD/endpointing/interruption/TTS. |
| D3 | **Two brains behind one `DialogueBrain` protocol**: deterministic *fixture policy* (rule-based NLU + templates, default, no network) and *Claude* (Anthropic Messages API manual tool loop). | Fixture is labeled as simulated; it is not evidence of model quality. |
| D4 | **Permissions in code, not prompts**: `confirm_booking` succeeds only if the draft is complete, a server-authored read-back of the *same draft version* was fully delivered (not cut off by barge-in), and the latest user utterance passes a deterministic affirmative check — or the UI Confirm button is pressed with the matching draft version. | The model can request a confirmation but cannot grant one. |
| D5 | **Read-back text is server-authored** (template), appended to the agent reply; its char offsets are tracked so an interruption that cuts it off invalidates it. | Guarantees the user heard exactly what will be booked. |
| D6 | **SQLite with `BEGIN IMMEDIATE` + `UNIQUE(slot_id)` + `UNIQUE(idempotency_key)`**; drafts never hold slots; availability is re-checked inside the commit transaction. | Double-booking impossible even across processes; duplicate confirmations return the original booking. |
| D7 | Discrete 2-hour appointment windows (08:00, 10:00, 13:00, 15:00) per technician, weekdays, fixed reference date 2027-01-04, `America/Chicago`. | Simple, auditable calendar; window = unit of double-booking protection. |
| D8 | No audio is sent to or stored by the VoiceDesk server in browser-voice mode (text transcripts only); PII-like digit runs/emails are redacted before storage. | Privacy by default. Chrome's Web Speech recognition is processed by Google's service — disclosed in the consent dialog. |
| D9 | Live Claude defaults to `claude-opus-5-5` at effort `low`, `max_tokens` 1024, ≤4 tool rounds/turn, 15 s timeout, 1 retry, per-session token budget, server-side refusal fallback (`fallbacks: "default"`). Model is env-configurable. | Voice turns must be short and bounded. |
| D10 | Frontend: Next.js 16 / React 19 / TypeScript, calling the API directly (CORS allowlist), SSE for events. | Matches the brief; SSE lets worker-driven turns appear live in the UI. |
| D11 | A new caller turn cancels the in-flight turn (`409 superseded`). | Latest utterance wins in voice; never answer a stale question. |
| D12 | Single-process sessions (memory + SQLite snapshots); orphans ended on restart. | Honest semantics; scale-out would need a shared store. |

## Verified package versions (from PyPI/npm on 2026-12-23 and installed sources)

fastapi 0.168.4 (native `fastapi.sse`), uvicorn 0.58, pydantic 2.14, anthropic 2.25.0 (`beta.messages.create(fallbacks=…)` present), livekit-agents 1.9.7, livekit-api 2.1.0, next 16.5.3, react 19.3.1, livekit-client 2.26.x. Python 3.12, Node 26 (local).

## Risks

- Live voice cannot be fully verified here without LiveKit + STT/TTS provider credentials (paid/external) → implemented + contract-tested; live smoke marked pending.
- Browser speech requires a real microphone and a human speaker; automated tests cover the logic around it, not recognition quality.
- Fixture NLU is rule-based and brittle by design; holdout results will show that honestly.

## Test / evaluation strategy

Unit (NLU, policy gate, tools, store invariants), integration (API contract, SSE, concurrency stress, LiveKit bridge with fakes), e2e (served API + scenario run, browser UI smoke), scenario eval on dev/holdout in fixture mode; optional live Claude eval only with approval.

## Progress log

- 2026-12-23 — M1 done. Toolchain: uv 0.13.5, Python 3.12, Node 26, Docker 29.
- 2026-12-23 — M2/M3 backend: store, generator (264 slots, 170 open, sha256 57c1bcd7d471), fixture policy, Claude adapter, LiveKit token + worker, API, eval runner. Dev eval first run 8/10 → fixed two real NLU bugs ("Monday January 11" read as two dates; out-of-range date dropped the service) + offered-weekday resolution → 10/10. Holdout run once after freezing: 5/5 (same author wrote rules and holdout — optimistic). Added a post-freeze **probe** split: 3/6, reported as-is. Tests: 106 passed, 1 live skipped. Found and fixed a redaction regex bug via tests.
- 2026-12-23 — M4–M6. Frontend built (Next.js 16): start screen with transport/brain/consent, call panel (simulated playback + barge-in, PTT, mute, LiveKit), booking draft with stepper and versioned Confirm, insights (latency, redacted tool calls, events). Browser smoke (`scripts/ui_smoke.py`, Playwright + Chrome fake media) **found and fixed**: PTT stayed "Listening…" and held the meter stream until the recognizer's `end` event (release/mute now end it immediately); guided demo stalled on a reused DB (now accepts an offered alternative, guarded against a stale-view race). Mic-release assertion now instruments `getUserMedia` and checks every captured track is stopped.
- 2026-12-23 — Config review **found and fixed**: blank `ANTHROPIC_API_KEY=` (as copied from `.env.example`) enabled the Claude brain with an empty key → blank credentials are now unset (tests added); LiveKit SDK ignored `.env` credentials → worker exports them and fails fast with a clear message when unconfigured.
- 2026-12-23 — Delivery: `.env.example`, `Dockerfile` (non-root, `/readyz` healthcheck), `frontend/Dockerfile` (standalone, non-root), `compose.yaml` (project `voicedesk-08`, loopback ports, optional `livekit` profile), `.github/workflows/ci.yml` (lint/format/mypy/seed/pytest/eval reproducibility; frontend lint/typecheck/build; compose `--wait` readiness). Docs: README, ARCHITECTURE (actual), CASE_STUDY, EVALUATION_REPORT, DEPLOYMENT. Screenshots in `docs/screenshots/` captured by the smoke test.

## Verified results (2026-12-23, macOS arm64)

| Check | Command | Result |
|---|---|---|
| Seed | `uv run voicedesk seed` | 264 slots (170 open), catalog `57c1bcd7d471`, scenarios `96b475be501f` |
| Lint/format | `uv run ruff check src tests scripts` · `ruff format --check` | clean |
| Types | `uv run mypy` | strict, 31 files, no issues |
| Tests | `uv run pytest -q` | 110 passed, 1 skipped (live) |
| Eval | `uv run voicedesk eval --split dev/holdout/probe` | 10/10 · 5/5 · 3/6 task success; invariants 100% everywhere; concurrency 1/24 booked |
| Eval reproducibility | `scripts/check_eval_reproducible.py` ×3 | identical |
| Frontend | `npm run lint` · `npm run typecheck` · `npm run build` | clean |
| Browser smoke | `uv run --group e2e python scripts/ui_smoke.py` | passed (dev servers; docker compose; reused-DB fallback with `--reused-db`) |
| Containers | `docker compose up --build -d --wait` | api + ui healthy, non-root, 127.0.0.1 only |
| CI workflow | GitHub Actions run 51405945384 on `40de769` | backend, frontend and container jobs all passed |

## Pending (needs owner input)

- Live Claude run (key + spend approval): `VOICEDESK_RUN_LIVE_TESTS=1 uv run pytest tests/live -m live -s`; `uv run voicedesk eval --brain claude --split dev`.
- LiveKit end-to-end (LiveKit project + inference access): `uv run voicedesk worker dev`.
- Real-microphone latency benchmark (human speaker).
- License selection.
