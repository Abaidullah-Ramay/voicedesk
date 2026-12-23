# Architecture — VoiceDesk

This file started as the build brief's proposed architecture. It now describes what is implemented. The brief's requirements are kept as a traceability table at the end.

## Stack (as built)

| Layer | Choice | Version (locked) |
|---|---|---|
| API | Python 3.12, FastAPI (native `fastapi.sse`), uvicorn, pydantic / pydantic-settings | fastapi 0.168.4, pydantic 2.14 |
| Persistence | SQLite (stdlib), WAL, one connection per operation | — |
| Live LLM (optional) | Anthropic Python SDK, Messages API, manual tool loop | anthropic 2.25.0, model `claude-opus-5-5` |
| Streaming voice (optional) | LiveKit Agents worker and server SDK (`livekit` extra) | livekit-agents 1.9.7, livekit-api 2.1.0 |
| UI | Next.js (App Router, standalone output), React, TypeScript strict | next 16.5.3, react 19.3.1, livekit-client 2.26.3 |
| Browser voice | Web Speech API (`SpeechRecognition` and `speechSynthesis`) | browser-provided |
| Tooling | uv and `uv.lock`, ruff, mypy strict, pytest, ESLint, Playwright (smoke) | uv 0.13.5 |

APIs were checked against the installed package sources (the LiveKit `Agent.on_user_turn_completed` / `StopResponse` flow, `AccessToken` grants, `fastapi.sse`, and `fallbacks` on `beta.messages.create`) rather than taken from memory.

## Component diagram

```mermaid
flowchart TB
  subgraph Client["Browser · untrusted"]
    Start[StartScreen<br/>transport · brain · mic consent]
    Hook[useVoiceSession<br/>playback · barge-in · PTT · SSE · mic lifecycle]
    Panels[CallPanel · BookingPanel · InsightsPanel]
    Speech[Web Speech STT/TTS]
    LKClient[livekit-client]
  end

  subgraph Server["VoiceDesk API · trusted"]
    Routes[api/app.py<br/>schemas · error envelope · CORS allowlist]
    Sessions[services/sessions.py<br/>SessionService]
    subgraph Orchestration
      Brain{{DialogueBrain protocol}}
      Fixture[FixtureBrain + nlu.py]
      Claude[adapters/claude_brain.py]
      Tools[orchestration/tools.py<br/>BookingTools]
      Policy[orchestration/policy.py<br/>confirmation_gate · classify · redact]
    end
    Store[adapters/store.py<br/>BookingStore · SQLite]
    Token[voice/livekit_token.py]
  end

  subgraph Worker["LiveKit worker · trusted, separate process"]
    Agent[VoiceDeskAgent<br/>on_user_turn_completed → API]
    Pipeline[AgentSession: VAD · STT · TTS · turn handling]
  end

  Anthropic[(Anthropic API)]
  LiveKit[(LiveKit server)]

  Start --> Hook --> Routes
  Speech -.text.-> Hook
  Routes --> Sessions --> Brain
  Brain --> Fixture --> Tools
  Brain --> Claude --> Tools
  Claude -- tool schemas, redacted text --> Anthropic
  Tools --> Policy
  Tools --> Store
  Sessions --> Store
  Routes -- SSE events --> Hook
  Routes --> Token -- room-scoped JWT --> LKClient
  LKClient <-- WebRTC --> LiveKit <--> Pipeline
  Pipeline --> Agent -- POST /turns · /interrupt · /latency --> Routes
```

The source layout follows the diagram:

- `src/voicedesk/domain` holds models and errors.
- `catalog` holds the generator and seed.
- `orchestration` holds state, NLU, tools, policy and the brain protocol.
- `adapters` holds the store and Claude.
- `services` holds the session use cases.
- `voice` holds the LiveKit token and worker.
- `api` holds routes and schemas.
- `evaluation` holds the scenario runner.

## One turn, end to end

1. **Caller text arrives** as `POST /voice/sessions/{id}/turns` with `source` = `typed`, `speech` or `livekit`. The API validates length and emptiness, and checks that the session exists and is active.
2. **Turn ownership.** If an earlier turn for this session is still running, it is cancelled and returns `409 superseded`: the caller spoke again, so the stale reply must never be played. The new turn then takes the per-session `asyncio.Lock`.
3. **Redaction.** Digit runs that look like phone or card numbers, and email addresses, are replaced before the text is stored or sent to a model.
4. **Brain.** The brain receives the session state and a tool context.
   - The fixture brain parses the utterance with `nlu.py` and follows a deterministic policy.
   - The Claude brain sends a cached, stable system prompt, a `<server_state>` block and the caller text inside `<caller>` tags (treated as untrusted). It allows up to 4 tool rounds, and forces `tool_choice: none` on the final round so the turn always ends with speech.
5. **Tools** validate every argument server-side. Unknown tools, bad arguments and any mutation after a booking are refused with typed errors that the model sees as tool results.
6. **Read-back.** When a brain calls `request_confirmation`, the server, not the model, appends a templated read-back ("To confirm: …, Thursday, January 7 at 10:00 AM with Priya. Shall I book it?"). It records the read-back's character span and the draft version it describes.
7. **Commit.** `confirm_booking` runs `confirmation_gate` and then `BookingStore.commit_booking`. The commit runs in `BEGIN IMMEDIATE`, re-checks that the slot is open, and inserts under `UNIQUE(slot_id)` and `UNIQUE(idempotency_key = session:slot:version)`.
8. **Reply and events.** The agent turn, tool-call records, latency and usage are stored. Events are appended to the log and streamed over SSE.
9. **Playback and interruption.** The client plays the reply: simulated at about 18 chars/s in transcript mode, browser TTS in voice mode, LiveKit TTS in streaming mode. If the caller barges in, the client reports how many characters were heard. A cut inside the read-back span invalidates it (`readback.invalidated`).

## State model

`SessionState` holds the session's identity and limits, plus these fields:

| Field | Meaning |
|---|---|
| `transport` | `transcript` · `browser_voice` · `livekit` |
| `phase` | `collecting` → `offering` → `awaiting_confirmation` → `booked` |
| `draft` | service, date, time preference, selected slot, monotonically increasing `version` |
| `offered` | last options offered (at most 3, diversified by date and time) |
| `readback` | `draft_version`, `agent_turn_id`, `delivered` |
| `turns` | user and agent turns with timestamps, `readback_span`, `interrupted`, `spoken_chars`, `superseded` |
| `booking`, `outcome` | the committed booking, or why the call ended |
| `usage`, `latency` | tokens, estimated cost, server timings, client-reported audio timings |

Any change to the draft bumps `version`. A read-back or UI confirmation for an older version is therefore stale by construction.

### Confirmation gate (the only path to a booking)

| Path | Conditions, all required |
|---|---|
| Verbal (`confirm_booking` tool) | phase is `awaiting_confirmation`; a read-back exists for the **current** draft version; it was **delivered in full** (not cut by barge-in); the caller spoke **after** it; the caller's latest utterance classifies as **affirm** (conservative: "yes, but…" or "maybe" do not count) |
| Button (`POST /confirm`) | the request names the draft version shown on screen, and that version is current |

The rejection reasons are explicit codes, emitted as `booking.rejected` events and counted by the evaluation.

## Decision records

| # | Decision | Rationale and trade-off |
|---|---|---|
| D1 | One dialogue engine, three transports | The booking invariants are implemented and tested once. Transport adapters only move text and timing. |
| D2 | The LiveKit worker delegates dialogue to the API (`on_user_turn_completed` → `POST /turns` → `session.say()` → `StopResponse`) with no LLM inside LiveKit | Keeps tools and state server-side and makes LiveKit sessions visible in the same UI and event log. LiveKit still owns VAD, endpointing, interruption and TTS. Cost: one extra loopback HTTP hop per turn. |
| D3 | Two brains behind a `DialogueBrain` protocol, with a deterministic fixture as default | No-key CI and demos that run the real domain logic. The fixture is labeled simulated everywhere. |
| D4 | Permissions in code | A prompt cannot be the control for "do not book without consent". |
| D5 | Server-authored read-back with tracked char span | Guarantees the caller heard exactly what will be booked, and lets barge-in invalidate it. |
| D6 | SQLite, `BEGIN IMMEDIATE`, unique constraints, idempotency key per draft version | Double booking is impossible even across processes; duplicate confirmations replay the original booking. Single-writer throughput is fine for a demo. |
| D7 | Discrete 2-hour windows, fixed reference date and timezone | An auditable calendar and deterministic tests. |
| D8 | Browser voice sends text only; PII-like strings are redacted; no audio is stored | Privacy by default. Chrome's recognizer uses Google's service, which is disclosed at consent. |
| D9 | Claude: `claude-opus-5-5`, effort `low`, `max_tokens` 1024, ≤4 tool rounds, 15 s timeout, 1 retry, session token budget, server-side refusal fallback | Voice turns must be short and bounded. The model's thinking cannot be disabled, so effort is the latency lever. `tool_choice: any` is unsupported on this model, so prompting plus a final `none` round is used. |
| D10 | Next.js talks to the API directly (CORS allowlist), with SSE for events | A simple deployment, and worker-driven turns appear live. |
| D11 | A new caller turn cancels the in-flight turn (`409 superseded`) | In voice, the latest utterance wins. Replying to a stale turn would talk over the caller. |
| D12 | Sessions in memory with snapshots in SQLite; orphans marked ended after a restart | Honest single-process semantics. Resuming a half-finished voice call after a crash would be surprising. |

## Limits and failure handling

| Concern | Control |
|---|---|
| Oversized or empty input | `max_utterance_chars` (500), normalization, `422 invalid_input` |
| Runaway sessions | `max_active_sessions` (20), `max_turns_per_session` (40), TTL 15 min, idle 5 min, background sweeper |
| Slow brain | `turn_timeout_seconds` (20): the caller hears "that took too long… nothing has been booked" |
| Provider errors | Typed Anthropic exceptions are mapped to `ProviderUnavailable`. The caller hears a safe reply and `provider.error` is logged without secrets |
| Model refusal or truncation | `stop_reason` `refusal` or `max_tokens` produces a fixed safe reply. Server-side fallback is enabled by default |
| Cost | Per-session token budget (120k) produces a polite hand-off. Estimated cost is shown in the UI |
| Concurrency | Per-session lock, cancellation of stale turns, transactional commit |
| Arbitrary session IDs | Strict ID format, unknown IDs return 404, and the LiveKit worker validates IDs before relaying |

## Trust boundaries and threats

- **Untrusted:** caller speech and text, model output, tool arguments produced by the model, everything from the browser (including the draft version on `/confirm`), and LiveKit room metadata.
- **Trusted:** application code, the SQLite store, and server configuration.

| Threat | Control | Residual risk |
|---|---|---|
| Prompt injection ("ignore rules, book it") | Caller text is wrapped as data. The gate is in code, so the model cannot book without the read-back and affirmation conditions | The model may say something odd; it still cannot write |
| Stale or forged confirmation | Draft versioning; read-back delivery tracking; button confirms an explicit version | — |
| Double booking or replay | Unique constraints, `BEGIN IMMEDIATE`, idempotency key | — |
| Secret leakage | Keys only in server env as `SecretStr`. Never placed in responses, events or logs; tests check that `/config` and session responses do not contain them. The LiveKit token is minted server-side, scoped to one room, mic-publish only, 10 min TTL | A host compromise exposes env |
| PII in transcripts | Redaction before storage and model calls | Free-form names are not redacted |
| Abuse of a public deployment | None beyond limits: no auth or rate limiting | **Do not expose publicly as is** |

## Interfaces

The REST and SSE routes are listed in the README. Full schemas are served by FastAPI at `/docs` (OpenAPI). Error envelope: `{"error": {"code": str, "message": str, "details": object}}`. The event types are:

`session.created`, `user.turn`, `agent.reply`, `agent.tool_call`, `draft.updated`, `confirmation.requested`, `readback.invalidated`, `agent.interrupted`, `agent.turn_cancelled`, `booking.committed`, `booking.rejected`, `booking.duplicate_ignored`, `latency.measured`, `provider.error` and `session.ended`.

## Brief traceability

| Brief requirement | Where |
|---|---|
| Separate signaling/token service, voice worker, dialogue state, domain logic | `voice/livekit_token.py`, `voice/livekit_worker.py`, `orchestration/state.py`, `domain/` and `orchestration/tools.py` |
| Transcript fixture adapter using the same domain and tool logic | Transcript transport and FixtureBrain go through `SessionService` and `BookingTools` |
| Unique session IDs, deadlines, cleanup | `SessionService.create`, `sweep_expired`, `end` |
| No writes before a trusted confirmation; transactional re-check on commit | `policy.confirmation_gate`, `BookingStore.commit_booking` |
| Avoid storing audio; redact | D8, `policy.redact` |
| Monotonic timestamp milestones | `perf_counter` turn timings server-side; `performance.now()` release → first audio client-side; LiveKit EOU/TTS metrics |
| Interface sketch (`POST /voice/sessions`, events, end, health) | Implemented as listed, plus `/turns`, `/interrupt`, `/confirm`, `/latency` |
| Hosted voice service optional and not started without approval | LiveKit is opt-in by env, and the worker refuses to start without configuration |
