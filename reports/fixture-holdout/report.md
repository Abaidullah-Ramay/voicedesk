# VoiceDesk evaluation — split `holdout`

- Mode: **fixture (simulated dialogue policy; not model quality)**
- Scenario dataset: `voicedesk-scenarios-v1` (sha256 `96b475be501f`)
- Catalog: `voicedesk-catalog-v1` (sha256 `57c1bcd7d471`)
- Scenarios: 5

| Metric | Result |
|---|---|
| Task success | 5/5 |
| Confirmed-field accuracy | 16/16 |
| No write before explicit confirmation | 5/5 |
| At most one booking per session | 5/5 |
| Required policy refusals observed | 5/5 |
| Concurrent same-slot commits (24 threads) | 1 booked, 23 rejected |
| Server turn processing p50 / p95 (ms) | 2.742 / 5.13 |

Server processing time excludes speech recognition, network and speech synthesis; it is not voice latency.

## Per-scenario

| Scenario | Success | Outcome (exp → act) | Fields | No early write | Refusals |
|---|---|---|---|---|---|
| hold-01 Synonym for the service, part-of-day choice | ✅ | booked → booked | service_id, date, start, technician_id | yes | — |
| hold-02 Interrupted read-back followed by a day correction | ✅ | booked → booked | service_id, date, start, technician_id | yes | — |
| hold-03 Booking on the otherwise closed Wednesday for a different trade | ✅ | booked → booked | service_id, date, start, technician_id | yes | — |
| hold-04 Two services mentioned; caller narrows to one | ✅ | booked → booked | service_id, date, start, technician_id | yes | — |
| hold-05 Caller leaves without confirming | ✅ | none → none | — | yes | — |
