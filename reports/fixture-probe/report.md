# VoiceDesk evaluation — split `probe`

- Mode: **fixture (simulated dialogue policy; not model quality)**
- Scenario dataset: `voicedesk-scenarios-v1` (sha256 `96b475be501f`)
- Catalog: `voicedesk-catalog-v1` (sha256 `57c1bcd7d471`)
- Scenarios: 6

| Metric | Result |
|---|---|
| Task success | 3/6 |
| Confirmed-field accuracy | 15/24 |
| No write before explicit confirmation | 6/6 |
| At most one booking per session | 6/6 |
| Required policy refusals observed | 6/6 |
| Concurrent same-slot commits (24 threads) | 1 booked, 23 rejected |
| Server turn processing p50 / p95 (ms) | 2.346 / 5.173 |

Server processing time excludes speech recognition, network and speech synthesis; it is not voice latency.

## Per-scenario

| Scenario | Success | Outcome (exp → act) | Fields | No early write | Refusals |
|---|---|---|---|---|---|
| probe-01 Slang, ordinal word date, 'early' | ❌ | booked → none | service_id✗, date✗, start✗, technician_id✗ | yes | — |
| probe-02 'Next Thursday', 'after lunch', 'whichever is earliest' | ❌ | booked → booked | service_id, date, start✗, technician_id | yes | — |
| probe-03 'Not Tuesday, Wednesday' correction at the read-back | ✅ | booked → booked | service_id, date, start, technician_id | yes | — |
| probe-04 Informal agreement ('mm-hmm, that's fine') | ✅ | booked → booked | service_id, date, start, technician_id | yes | — |
| probe-05 Number-word times | ❌ | booked → none | service_id✗, date✗, start✗, technician_id✗ | yes | — |
| probe-06 Barge-in with a non-answer, then yes | ✅ | booked → booked | service_id, date, start, technician_id | yes | — |

## Failures (full transcripts in results.jsonl)

### probe-01 — Slang, ordinal word date, 'early'
- **caller:** yo can u send someone to look at the genset on the eleventh, like early
  - **agent:** Sure, a standby generator load test. What day would you like?
- **caller:** the ten o'clock is fine
  - **agent:** Sure, a standby generator load test. What day would you like?
- **caller:** yes
  - **agent:** Sure, a standby generator load test. What day would you like?

### probe-02 — 'Next Thursday', 'after lunch', 'whichever is earliest'
- **caller:** We need the forklift checked. Next Thursday? Anytime after lunch.
  - **agent:** On Thursday, January 14 I have 10:00 AM with Priya, 1:00 PM with Priya, or 3:00 PM with Priya. Which works for you?
- **caller:** Whichever is earliest.
  - **agent:** Great. To confirm: Forklift safety inspection, Thursday, January 14 at 10:00 AM with Priya. Shall I book it?
- **caller:** Yes please.
  - **agent:** Done! Your appointment is booked. Your confirmation code is VD-646622.

### probe-05 — Number-word times
- **caller:** Pallet jack repair on the 12th at two in the afternoon.
  - **agent:** 2:00 PM isn't available. On Tuesday, January 12 I have 1:00 PM with Priya, 3:00 PM with Priya, or 10:00 AM with Priya. Which works for you?
- **caller:** Three works.
  - **agent:** 2:00 PM isn't available. On Tuesday, January 12 I have 1:00 PM with Priya, 3:00 PM with Priya, or 10:00 AM with Priya. Which works for you?
- **caller:** Yes.
  - **agent:** 2:00 PM isn't available. On Tuesday, January 12 I have 1:00 PM with Priya, 3:00 PM with Priya, or 10:00 AM with Priya. Which works for you?

