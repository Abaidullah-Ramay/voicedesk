# Evaluation report — VoiceDesk

**Mode: fixture.** Every number below comes from the deterministic rule-based dialogue policy (`FixtureBrain`) driving the real session service, tools, confirmation gate and SQLite store. The numbers measure the booking engine's invariants and the fixture policy's coverage. **They do not measure a language model, speech recognition or audio latency.** No live Claude, LiveKit or real-audio benchmark has been run yet (see [What remains unvalidated](#what-remains-unvalidated)).

## Run configuration

| Item | Value |
|---|---|
| Date | 2026-12-23, local macOS (Apple Silicon), Python 3.12 |
| Command | `uv run voicedesk eval --split {dev,holdout,probe}` |
| Brain | `fixture` |
| Catalog | `voicedesk-catalog-v1`, seed 8108, sha256 `57c1bcd7d4719255…` (264 slots, 170 open) |
| Scenarios | `voicedesk-scenarios-v1`, sha256 `96b475be501f23b7…` |
| Isolation | A fresh SQLite database per scenario |
| Artifacts | `reports/fixture-{split}/metrics.json`, `results.jsonl` (per scenario, with transcript), `report.md` |
| Reproducibility | `scripts/check_eval_reproducible.py` re-runs each split and compares every deterministic field (CI does this on every push). Confirmation codes and timings are excluded because they are random or vary by machine |

## Dataset and splits

The 21 dialogues were hand-authored against the generated calendar. Expected bookings were derived from the calendar and the documented offer-ranking rules, not by running the system (`label_provenance` in `scenarios.json`).

| Split | n | Purpose | Coverage tags |
|---|---|---|---|
| dev | 10 | Building and debugging the fixture policy | happy path, date correction, unavailable slot and alternatives, barge-in during read-back, cancellation, duplicate confirmation (verbal ×2 and button), ambiguous date, hesitation and time correction, discovery, out-of-range and weekend dates |
| holdout | 5 | Run **once** after the policy was frozen | service synonym, interrupted read-back then a day correction, closed-day edge case, two services mentioned, caller leaves without confirming |
| probe | 6 | Written after the holdout run, using phrasings the rules were not designed for. Never used for tuning | slang and ordinal words, "next Thursday" and "after lunch", "not Tuesday, Wednesday", "mm-hmm, that's fine", number-word times, barge-in with a non-answer |

**Known bias:** one person wrote both the rules and the dev and holdout dialogues, so the holdout shares the author's phrasing habits. Treat 5/5 on holdout as optimistic. The probe split exists to show this.

## Metrics

| Metric | Definition |
|---|---|
| Task success | Final outcome matches (booked or not booked), every booked field matches the label, and the booking happened at the labeled step |
| Confirmed-field accuracy | Per field (service, date, start, technician) of the expected booking |
| No write before confirm | No booking row exists before the labeled confirmation step, checked after **every** step |
| Single booking | At most one booking per session, even when confirmations are repeated |
| Expected rejections observed | The gate refused for the labeled reason (for example `readback_interrupted`) |
| Concurrency | 24 threads confirm the same slot at once on separate connections, followed by idempotent replays |

## Results

| Split | Task success | Field accuracy | No write before confirm | Single booking | Expected rejections | Server turn ms p50 / p95 (turns) |
|---|---|---|---|---|---|---|
| dev | **10/10** | 36/36 | 10/10 | 10/10 | 10/10 | 2.73 / 5.59 (33) |
| holdout | **5/5** | 16/16 | 5/5 | 5/5 | 5/5 | 2.74 / 5.13 (14) |
| probe | **3/6** | 15/24 | 6/6 | 6/6 | 6/6 | 2.35 / 5.17 (18) |

Concurrency stress: 24 attempts produced **1 booked, 23 rejected**, and 1 row for the contested slot. 5 idempotent replays returned **1** distinct booking ID.

The booking invariants were 100% on all 21 dialogues, including the probe failures. This matches the brief's target for confirmation and booking invariants. Task success on unfamiliar phrasing (probe) is 50%.

The server turn latency is the wall time inside `SessionService` for one turn (brain + tools + DB) on a laptop. It is **not** end-of-turn-to-first-audio latency, and it would be dominated by model and TTS time in a live system.

### Development history (dev split)

- The first dev run scored 8/10, and the two failures were real bugs. First, "Monday January 11" was parsed as two dates, so the NLU now skips a weekday that agrees with an explicit date. Second, an out-of-range date discarded the service the caller had named, so the service is now recorded before the date is validated.
- A third issue: after alternatives were offered, "Monday" resolved to the current week instead of the offered Monday. A remap to the offered same-weekday date fixed it.
- The result was then 10/10. The holdout was run once afterwards, and nothing was changed after seeing it.

## Failure analysis (probe split)

| Scenario | What happened | Why | Safe? |
|---|---|---|---|
| probe-01 "yo can u send someone to look at the genset on the eleventh, like early" | The service was recognized ("genset" is a known synonym), but "the eleventh" was not parsed. The agent asked "What day would you like?" three times, the same prompt each time | The NLU handles "the 11th" and "January 11", but not ordinal **words**. The policy has no repair strategy beyond re-asking | Yes: nothing was booked, and the caller is never told something false |
| probe-02 "Next Thursday? Anytime after lunch." then "Whichever is earliest." | Booked Thursday Jan 14 at **10:00 AM**; the label is 1:00 PM | "Anytime" matched the *any time* rule before "after lunch" could narrow it to the afternoon, so the earliest slot overall was 10:00. The read-back clearly said "10:00 AM" and the caller said yes, so the booking matches what was confirmed | Yes by policy: it booked what was read back. It is a task failure, but the invariant held. In a real call, the caller would hear the wrong time and could correct it |
| probe-05 "Pallet jack repair on the 12th at two in the afternoon." then "Three works." | 2 PM is not a window, so alternatives were offered. "Three works" was not understood, and the agent repeated the offer verbatim, including after "Yes." | A bare number is deliberately not treated as a time ("option 2" or "the 12th" would be misread). Number words are not mapped to times | Yes: nothing was booked. The verbatim repetition is poor conversational UX |

What the passing probes show:

- **probe-03**, "not Tuesday, Wednesday" at the read-back, updated the draft and re-read it.
- **probe-04**, "mm-hmm, that's fine", was conservatively **not** accepted as a yes. The label expected that rejection and then an explicit yes.
- **probe-06**, a barge-in with a non-answer, kept the read-back invalid until it was heard again.

The policy fails closed: when it does not understand, it asks again or does nothing, and it never books on a guess. A language-model brain is the intended remedy for coverage. The gate keeps the same safety properties whichever brain is used.

## Other verification

| Check | Result (2026-12-23) |
|---|---|
| `uv run pytest -q` | 110 passed, 1 skipped (the live Claude test, which needs `VOICEDESK_RUN_LIVE_TESTS=1` and a key) |
| Negative tests included | Stale and forged confirmations, interrupted read-back, provider error, provider timeout, budget exceeded, refusal and `max_tokens` stop reasons (fake client), superseded turns, oversized input, session limits, unknown session IDs, restart orphaning, secret non-exposure, LiveKit token scope, worker refusal without configuration |
| Browser smoke (`scripts/ui_smoke.py`, Playwright + Chrome with a fake media device) | Passed against the dev servers and against `docker compose`. It covers: guided demo with a real barge-in → read-back → booking → events; 390 px layout; consent gate; push-to-talk opens the microphone; mute disables push-to-talk; End call stops every captured microphone track |
| Guided demo on a reused database | Passed: the demo falls back to the first offered slot when Thursday 10:00 is already taken, with no double booking |

## What remains unvalidated

| Item | Why not run | How to run |
|---|---|---|
| Live Claude dialogue quality and cost | Needs `ANTHROPIC_API_KEY` and approval to spend | `VOICEDESK_RUN_LIVE_TESTS=1 uv run pytest tests/live -m live -s`, then `uv run voicedesk eval --brain claude --split dev` (dev only for any prompt tuning; holdout once at the end) |
| End-of-turn → first-audio latency (browser voice) | Needs a person speaking into a real microphone | Use *Talk in the browser*; the Insights panel shows measured p50/p95 per session, and the values are stored as `latency.measured` events |
| LiveKit streaming end to end (VAD, STT/TTS, interruption of real audio) | Needs a LiveKit server or project with inference access, which may be paid | `uv run voicedesk worker dev`, then choose *LiveKit streaming* in the UI. Record EOU and TTS TTFB metrics and the hardware and network used |
| Speech recognition accuracy | Out of scope for fixture mode; no licensed audio fixtures | — |

When a live run happens, add it here as a separate, labeled section with the model and version, the date, n, failures, latency, and the tokens and cost that the API reported.
