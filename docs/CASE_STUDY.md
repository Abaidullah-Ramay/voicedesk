# Case study — VoiceDesk

## Problem

Voice agents fail in ways chat agents do not:

- People interrupt.
- They correct themselves mid-sentence ("Wednesday — actually, Thursday").
- They say "yes" to a half-heard sentence.
- Two callers can reach for the same slot at the same moment.

If the agent books on its own judgement, a misheard word becomes a wrong appointment. The goal was a demonstrable voice booking assistant for a fictional equipment-service center, in which those failure modes are handled by design and can be shown, not just claimed.

## Constraints

- Everything synthetic, with no real bookings or recordings.
- It must run with **no API keys**, deterministically, for reviewers and CI.
- Real provider paths must exist and be honest about what has and has not been verified.
- No paid service starts without the owner's approval.

## Key decisions

1. **Consent is a code path, not a prompt instruction.** The model, or the rule-based policy, can only *request* confirmation. The server then writes the read-back itself, from the draft, and records which draft version it describes and where it sits in the spoken reply. `confirm_booking` checks four things:
   - the read-back is for the current version;
   - it was heard in full;
   - the caller spoke after it;
   - the reply is an unambiguous yes.

   "Mm-hmm, that's fine" is not a yes. A UI button is the second path, and it confirms a specific version.
2. **Barge-in is data.** Each interruption reports how many characters of the agent's turn were heard. A cut inside the read-back span invalidates it. A new utterance also cancels a still-running turn, so the agent never answers a stale question.
3. **The database is the last line of defense.** `BEGIN IMMEDIATE`, `UNIQUE(slot_id)`, a per-draft-version idempotency key, and a re-check inside the transaction. Duplicate "yes, yes" plus a button press produces one booking. 24 concurrent attempts on one slot produce one booking.
4. **One engine, three transports.**
   - Typed transcript with simulated speaking pace, so barge-in can be tried without audio.
   - Browser push-to-talk with Web Speech; the server only sees text.
   - LiveKit Agents for real streaming. The worker hands each final transcript to the same API and speaks the reply, so its turns show up in the same UI, log and evaluation.
5. **Two brains, one protocol.** A deterministic fixture policy is the default: it is honest about being simulated and makes CI meaningful. A Claude brain uses a bounded manual tool loop: low effort, ≤4 tool rounds, timeouts, a token budget, a refusal fallback, and safe spoken replies on every failure path.

## Architecture

```mermaid
sequenceDiagram
  autonumber
  participant C as Caller (browser)
  participant A as API · SessionService
  participant B as Brain (fixture | Claude)
  participant T as Tools + gate
  participant D as SQLite
  C->>A: "Wednesday morning, forklift inspection"
  A->>B: state + redacted text
  B->>T: check_availability
  T->>D: open slots
  B-->>A: "Nothing Wednesday… Thursday 8, 10 or 1?"
  A-->>C: reply (playing…)
  C->>A: barge-in (heard 138/250 chars)
  C->>A: "Actually, Thursday, around ten"
  B->>T: select_slot, request_confirmation
  A-->>C: "To confirm: … Thursday 10:00 AM with Priya. Shall I book it?" (span tracked, v2)
  C->>A: played in full
  C->>A: "Yes, book it."
  B->>T: confirm_booking
  T->>T: gate: v2 current · delivered · spoke after · affirm
  T->>D: BEGIN IMMEDIATE · re-check · INSERT (unique slot, idempotency key)
  A-->>C: "Done! VD-42B0A5" + events over SSE
```

The full component diagram and decision records are in [ARCHITECTURE.md](ARCHITECTURE.md).

## Evidence

All of the following were run locally on 2026-12-23. Details are in [EVALUATION_REPORT.md](EVALUATION_REPORT.md).

- **Booking invariants: 21/21 dialogues** (dev, holdout and probe) showed no write before confirmation and a single booking per session. The concurrency stress produced 1 booking out of 24, and the idempotent replays returned one booking ID.
- **Fixture policy task success:** dev 10/10 and holdout 5/5 (optimistic, because the same author wrote both). On a probe set written afterwards with unfamiliar phrasing, **3/6**. The three failures fail closed: the agent re-asks, or books exactly what it read back.
- **Tests:** 110 passing (1 live test skipped without a key). This includes negative tests for stale and forged confirmations, interrupted read-backs, provider failures and timeouts, budget exhaustion, refusals, superseded turns, restarts and secret exposure.
- **Browser:** a Playwright smoke test drives the real UI in Chrome. It runs the guided demo with a genuine barge-in, checks the 390 px layout and the voice-mode consent gate, and verifies that ending the call stops every microphone track. It passed against the dev servers and against the Docker stack.

## What went wrong along the way

- The first dev run found two real parser bugs (a date mentioned twice was read as two dates; an invalid date dropped the service), which were fixed against dev only.
- A unit test exposed a redaction regex that swallowed the space after a number.
- The browser smoke test exposed that push-to-talk stayed in "Listening…" and kept the level-meter stream open until the recognizer's `end` event arrived. Release and mute now end listening and free the stream at once.
- Re-running the guided demo against the same database stalled, because its slot had been taken by the earlier run. The demo now accepts an offered alternative.
- Blank `ANTHROPIC_API_KEY=` lines copied from `.env.example` would have enabled a Claude brain with an empty key. Blank credentials are now treated as unset.
- LiveKit credentials in `.env` were invisible to the LiveKit SDK, which reads only the process environment. The worker now exports them, and refuses to start without them.

## Outcomes and limits

What exists:
- A runnable, keyless demo of a voice-booking flow, with interruption handling and a code-enforced consent gate.
- A reproducible evaluation with an honest failure analysis.
- Real adapters for Claude and LiveKit that are contract-tested but **not yet run live**.

Not yet shown:
- Model dialogue quality.
- Real end-of-turn-to-first-audio latency.
- Speech recognition accuracy.

All three need credentials or a human with a microphone, and the steps are in [DEPLOYMENT.md](DEPLOYMENT.md#live-verification-checklist). The system is single-process and has no authentication; it is a local demo, not a production service.
