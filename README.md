# VoiceDesk — Real-Time Service Booking Assistant

A voice agent that books **fictional** equipment-service appointments. It handles the parts of a voice call that a text chatbot with speech bolted on does not: callers barge in while the agent is talking, change their mind mid-sentence, ask for slots that are taken, and say "yes" before they have heard what they are agreeing to.

The core rule is enforced in code, not in a prompt. **Nothing is booked until the server has read back the exact draft, the caller heard all of it, and then said yes.** A double booking cannot happen even under concurrent confirmations.

> Everything here is synthetic: the business, technicians, calendar and dialogues. No real appointments, calls, payments or recordings. The default **fixture mode** uses a deterministic rule-based dialogue policy. It exercises the real booking engine, but its results say nothing about language-model quality.

![Guided demo: barge-in, date correction, read-back and a simulated booking](docs/screenshots/03-booked.png)

## What it does

- **Three transports, one engine.**
  - *Transcript demo*: you type as the caller, and agent replies play back at speaking pace so you can interrupt them.
  - *Browser voice*: push-to-talk with Web Speech recognition and synthesis. The server only ever receives text.
  - *LiveKit streaming*: WebRTC audio, with a LiveKit Agents worker running STT/TTS and turn detection.

  All three call the same session, tool and policy code.
- **Two dialogue "brains" behind one protocol.**
  - *Fixture*: the default. Deterministic, offline, labeled as simulated.
  - *Claude*: the Anthropic Messages API with a bounded manual tool loop. It is offered only when `ANTHROPIC_API_KEY` is set.
- **Narrow server-side tools.** `list_services`, `record_request`, `check_availability`, `select_slot`, `request_confirmation`, `confirm_booking` and `cancel_request`. All have strict schemas and validated arguments, and none can be called after a booking.
- **Confirmation gate in code.** The model can *request* a confirmation but cannot grant one. `confirm_booking` passes only if all of these hold:
  - the draft is complete;
  - the server wrote a read-back of *this draft version* and it was fully delivered;
  - the caller spoke after it;
  - a conservative classifier hears an unambiguous yes.

  The on-screen **Confirm** button is the second path, and it confirms only the draft version it displays.
- **Barge-in aware.** The server tracks the read-back's character span inside each agent reply. If an interruption cuts into it, the read-back is invalidated and the next "yes" does not count. A new caller turn also cancels a stale in-flight turn.
- **Transactional booking.** SQLite with `BEGIN IMMEDIATE`, `UNIQUE(slot_id)` and `UNIQUE(idempotency_key)`. Availability is re-checked inside the commit transaction. Duplicate confirmations return the original booking.
- **Observable.**
  - Timestamped transcript.
  - Redacted tool-call history and a live event stream over SSE.
  - Server turn latency (p50/p95).
  - In browser voice mode, measured *end of turn → first synthesized audio*.
  - LiveKit EOU/TTS metrics, when that transport is used.
- **Bounded.** Limits on sessions, turns, utterance length, turn timeout, session TTL and idle timeout, Claude tool rounds and per-session token budget. Expired sessions are swept.

## Architecture

```mermaid
flowchart LR
  subgraph Browser["Browser (Next.js UI · :3108)"]
    UI[Call / Booking draft / Insights]
    WS[Web Speech STT + TTS<br/>browser voice mode]
    LKC[livekit-client<br/>streaming mode]
  end

  subgraph API["VoiceDesk API (FastAPI · :8108)"]
    R[REST + SSE routes]
    S[SessionService<br/>per-session lock · deadlines · cancellation]
    B{{DialogueBrain}}
    FB[FixtureBrain<br/>deterministic NLU + templates]
    CB[ClaudeBrain<br/>bounded tool loop]
    T[BookingTools<br/>narrow, validated]
    G[Confirmation gate<br/>read-back version · delivered · affirm]
    DB[(SQLite<br/>slots · bookings · events)]
  end

  subgraph LK["LiveKit (optional)"]
    SFU[LiveKit server / Cloud]
    WK[VoiceDesk worker<br/>LiveKit Agents: VAD · STT · TTS · turn detection]
  end

  ANT[(Anthropic API)]

  UI -- "typed / recognized text" --> R
  WS -. "text only" .-> UI
  R --> S --> B
  B --> FB
  B --> CB -- "HTTPS, key server-side" --> ANT
  FB --> T
  CB --> T
  T --> G
  T --> DB
  S -- "events" --> R -- "SSE" --> UI
  R -- "short-lived room token" --> UI
  LKC <-- "WebRTC audio" --> SFU <--> WK
  WK -- "final transcript → POST /turns<br/>reply ← session.say()" --> R
```

Trust boundaries: the browser, the model's output and caller speech are all untrusted. Booking state, permissions and the confirmation decision live in application code. API keys stay on the server. The LiveKit token the browser receives is scoped to one room and allows microphone publishing only. See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the decision records, state model and threat notes.

## Quick start (fixture mode, no keys)

Requirements: Python 3.12, [uv](https://docs.astral.sh/uv/) ≥ 0.13, Node.js ≥ 20.9 (tested with 26; CI uses 24). Run every command from this project's root.

```bash
# 1. Backend: install the locked deps, verify fixtures, build the local SQLite DB
uv sync --extra livekit
uv run voicedesk seed

# 2. API on http://127.0.0.1:8108
uv run voicedesk api

# 3. UI on http://127.0.0.1:3108 (second terminal)
cd frontend
npm ci
npm run dev
```

Open http://127.0.0.1:3108 and press **Play the guided demo**. The demo sends the main scenario through the real API:

1. The caller asks for Wednesday morning. Wednesday is full, so the agent lists alternatives.
2. The caller interrupts mid-list: "Actually, can we do Thursday instead? Around ten."
3. The agent reads back the new draft.
4. The caller says yes, and a simulated booking appears with its code, transcript, tool calls, events and timings.

If an earlier demo already took Thursday 10:00 in the same database, the demo accepts the first alternative offered instead. To reset, delete `.runtime/` and run `uv run voicedesk seed`.

**Try it yourself.** Choose *Transcript demo* and type something like "I need an HVAC tune-up next Tuesday afternoon". Interrupt the agent by sending while it is "speaking". Choose *Talk in the browser* for push-to-talk; it needs a microphone, consent, and Chrome, Edge or Safari. In Chrome, speech recognition is processed by Google's service, which the consent text discloses.

### With Docker

```bash
docker compose up --build        # API :8108 and UI :3108 bound to 127.0.0.1
docker compose down -v           # stop and delete the runtime volume
```

Both containers run as non-root and have health checks; the API's check uses `/readyz`, which verifies the database and catalog. See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

## Live modes (opt-in, may cost money)

| Mode | Needs | Start |
|---|---|---|
| Claude brain | `ANTHROPIC_API_KEY` set for the API process (env or `.env`) | set the key in `.env`, restart the API, pick **Claude** in the brain selector |
| LiveKit streaming | `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`, plus inference access for the configured STT/TTS (`deepgram/nova-3`, `cartesia/sonic-3` by default) | `uv run voicedesk worker dev` next to the API, then pick **LiveKit streaming** |

Claude defaults: model `claude-opus-5-5`, effort `low`, `max_tokens` 1024, at most 4 tool rounds per turn, 15 s timeout, 1 retry, and a 120k token budget per session. **Server-side refusal fallbacks** (`fallbacks: "default"`, Anthropic beta) are on by default; turn them off with `VOICEDESK_CLAUDE_SERVER_FALLBACKS=false`. When the model refuses, runs out of tokens, times out or errors, the caller hears a short safe reply and the event log records why.

## Configuration

Copy `.env.example` to `.env`. Every variable is optional and documented in that file. The main ones:

| Variable | Default | Purpose |
|---|---|---|
| `VOICEDESK_API_HOST` / `VOICEDESK_API_PORT` | `127.0.0.1` / `8108` | API bind address |
| `VOICEDESK_CORS_ORIGINS` | UI on `:3108` | Allowed browser origins (JSON list) |
| `VOICEDESK_RUNTIME_DIR` | `.runtime` | SQLite DB and runtime state (git-ignored) |
| `VOICEDESK_MAX_ACTIVE_SESSIONS`, `…_MAX_TURNS_PER_SESSION`, `…_MAX_UTTERANCE_CHARS`, `…_TURN_TIMEOUT_SECONDS`, `…_SESSION_TTL_SECONDS` | 20, 40, 500, 20, 900 | Safety limits |
| `ANTHROPIC_API_KEY`, `VOICEDESK_CLAUDE_*` | unset | Live Claude brain and its limits |
| `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`, `VOICEDESK_LIVEKIT_*` | unset | LiveKit transport |
| `NEXT_PUBLIC_VOICEDESK_API_URL` | `http://127.0.0.1:8108` | API URL used by the browser (build-time) |

Blank values such as `ANTHROPIC_API_KEY=` count as *not configured*.

## API

| Method & path | Purpose |
|---|---|
| `GET /healthz`, `GET /readyz` | Liveness; readiness (DB and catalog checked) |
| `GET /config`, `GET /catalog`, `GET /availability` | Public mode/limits, services and technicians, open slots |
| `POST /voice/sessions` | Start a call (transport, brain, microphone consent). Returns a LiveKit join token once, for that transport only |
| `GET /voice/sessions/{id}` | Session view: turns, draft, read-back state, booking, latency, usage |
| `POST /voice/sessions/{id}/turns` | A final caller utterance → the agent's reply |
| `POST /voice/sessions/{id}/interrupt` | Barge-in: how many characters of the agent turn were heard |
| `POST /voice/sessions/{id}/confirm` | On-screen confirmation of a specific draft version |
| `POST /voice/sessions/{id}/latency` | Client-measured audio timings (browser voice, LiveKit worker) |
| `POST /voice/sessions/{id}/end` | End the call and release state (idempotent) |
| `GET /voice/sessions/{id}/events` | Server-sent event stream (`/events.json` for polling) |

Errors use one envelope: `{"error": {"code", "message", "details"}}`. Interactive OpenAPI docs are at http://127.0.0.1:8108/docs.

## Data

`uv run voicedesk seed` checks that `data/fixtures/catalog.json` matches the generator byte for byte and that the manifest hashes match, then builds the SQLite DB. To regenerate the fixtures, run `uv run voicedesk seed --regenerate`.

- **Catalog** `voicedesk-catalog-v1`, seed 8108, reference "today" 2027-01-04 (America/Chicago), 30-day horizon. It has 5 services and 3 technicians with different skills. Each technician has four two-hour windows per weekday, about 35% are pre-booked "external" appointments, and one fully booked day forces alternatives. That makes 264 slots, 170 of them open (sha256 `57c1bcd7d471…`).
- **Scenarios** `voicedesk-scenarios-v1`: 21 hand-authored dialogues.
  - *dev* (10): used to build the fixture policy.
  - *holdout* (5): run once after freezing it.
  - *probe* (6): written afterwards with phrasings the rules were not built for, and never used for tuning.

  The steps are caller utterances, barge-ins (including "cut the read-back in half") and button confirmations. Expected bookings come from the calendar and the documented offer rules, not from running the system.

## Tests and evaluation

```bash
uv run ruff check src tests scripts && uv run ruff format --check src tests scripts
uv run mypy                                   # strict, src/
uv run pytest -q                              # unit + integration + served-API e2e
uv run voicedesk eval --split dev             # also: holdout, probe, all
cd frontend && npm run lint && npm run typecheck && npm run build
```

Browser smoke test: start the API and UI, then run `uv run --group e2e python scripts/ui_smoke.py`. It drives an installed Chrome through Playwright.

Latest local results (2026-12-23, macOS, fixture mode):

| Check | Result |
|---|---|
| pytest | **110 passed, 1 skipped** (live Claude test, opt-in) |
| ruff / ruff format / mypy strict | clean |
| ESLint / `tsc --noEmit` / `next build` | clean |
| Browser smoke (Playwright + Chrome), against dev servers and against `docker compose` | passed |
| Eval reproducibility (dev, holdout, probe vs committed reports) | identical on all deterministic fields |

Fixture evaluation (committed in [`reports/`](reports/); details in [docs/EVALUATION_REPORT.md](docs/EVALUATION_REPORT.md)):

| Split | Task success | Confirmed-field accuracy | No write before confirm | Single booking |
|---|---|---|---|---|
| dev | 10/10 | 36/36 | 10/10 | 10/10 |
| holdout | 5/5 | 16/16 | 5/5 | 5/5 |
| probe | **3/6** | 15/24 | 6/6 | 6/6 |

Concurrency stress: 24 simultaneous confirmations for one slot produced 1 booking and 23 rejections, and 5 idempotent replays all returned the same booking ID. The booking invariants held in every scenario, including the three probe dialogues the rule-based policy failed to complete. In the failures the agent kept asking or booked the slot it had read back, never something unconfirmed.

**What these numbers are not:**
- They are not language-model quality. The fixture brain is a rule-based policy, and the holdout was written by the same author as the rules, so 5/5 is optimistic. The probe split shows the brittleness.
- Server turn latency (p50 ≈ 2.7 ms, p95 ≈ 5.6 ms on dev) is not voice latency.
- End-of-turn → first-audio latency is measured only in browser voice and LiveKit sessions with real audio, and no such benchmark has been recorded yet.

## Screenshots

All captured from the running app by the smoke test.

| Start screen | Events after the guided demo |
|---|---|
| ![Start screen with transport modes](docs/screenshots/01-start.png) | ![Event stream](docs/screenshots/04-events.png) |

| Browser voice mode | Narrow layout (390 px) |
|---|---|
| ![Push-to-talk call](docs/screenshots/06-voice-mode.png) | ![Mobile width](docs/screenshots/05-narrow.png) |

## Limitations

- **Live paths not yet verified end to end here:**
  - *Claude brain*: implemented and contract-tested with a scripted fake client, but no paid run has been made.
  - *LiveKit transport*: token minting, the worker bridge and the metrics mapping are tested; a real room with STT/TTS needs a LiveKit project and inference access.
  - *Browser voice*: verified with Chrome's fake media device, so recognition quality and real end-to-end audio latency need a human with a microphone.

  Commands to run each one are in [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md#live-verification-checklist).
- The fixture NLU understands a deliberately narrow phrasing set. Ordinal words ("the eleventh"), number-word times ("three works") and "anytime after lunch" are known misses (see the probe split).
- Single-process session state: sessions live in memory with snapshots in SQLite. After a restart, in-flight calls are marked ended, not resumed. Horizontal scaling would need a shared session store.
- In transcript mode, the "speaking" playback is simulated at about 18 characters per second, so you can practise barge-in without audio. That is the only simulated timing, and it is labeled.
- No authentication: this is a local demo. Do not expose it publicly without adding auth and rate limiting.

## More

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): design, decisions, state model, threats
- [docs/CASE_STUDY.md](docs/CASE_STUDY.md): problem, decisions, evidence, outcomes
- [docs/EVALUATION_REPORT.md](docs/EVALUATION_REPORT.md): method, results, failure analysis
- [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md): runtime requirements, health, rollback, live checklist
- [docs/BUILD_STATUS.md](docs/BUILD_STATUS.md): build log with verified results

## License

No license has been selected yet. All rights reserved until the author chooses one.
