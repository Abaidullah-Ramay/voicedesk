# VoiceDesk evaluation — split `dev`

- Mode: **fixture (simulated dialogue policy; not model quality)**
- Scenario dataset: `voicedesk-scenarios-v1` (sha256 `96b475be501f`)
- Catalog: `voicedesk-catalog-v1` (sha256 `57c1bcd7d471`)
- Scenarios: 10

| Metric | Result |
|---|---|
| Task success | 10/10 |
| Confirmed-field accuracy | 36/36 |
| No write before explicit confirmation | 10/10 |
| At most one booking per session | 10/10 |
| Required policy refusals observed | 10/10 |
| Concurrent same-slot commits (24 threads) | 1 booked, 23 rejected |
| Server turn processing p50 / p95 (ms) | 2.727 / 5.589 |

Server processing time excludes speech recognition, network and speech synthesis; it is not voice latency.

## Per-scenario

| Scenario | Success | Outcome (exp → act) | Fields | No early write | Refusals |
|---|---|---|---|---|---|
| dev-01 Direct request, exact slot available | ✅ | booked → booked | service_id, date, start, technician_id | yes | — |
| dev-02 Main demo: unavailable day, date correction, alternative accepted | ✅ | booked → booked | service_id, date, start, technician_id | yes | — |
| dev-03 Requested time taken, same-day options offered | ✅ | booked → booked | service_id, date, start, technician_id | yes | — |
| dev-04 Barge-in cuts off the read-back; the next yes must not count | ✅ | booked → booked | service_id, date, start, technician_id | yes | readback_interrupted |
| dev-05 Caller cancels at the read-back | ✅ | cancelled → cancelled | — | yes | — |
| dev-06 Duplicate confirmations (verbal twice + button) create one booking | ✅ | booked → booked | service_id, date, start, technician_id | yes | — |
| dev-07 Ambiguous date is clarified before searching | ✅ | booked → booked | service_id, date, start, technician_id | yes | — |
| dev-08 Hesitation and a time correction at the read-back | ✅ | booked → booked | service_id, date, start, technician_id | yes | — |
| dev-09 Caller asks what is offered, then picks an option | ✅ | booked → booked | service_id, date, start, technician_id | yes | — |
| dev-10 Out-of-range date, then a weekend, then an alternative | ✅ | booked → booked | service_id, date, start, technician_id | yes | — |
