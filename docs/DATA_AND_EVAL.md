# Data and evaluation — VoiceDesk — Real-Time Service Booking Assistant

## Data source and synthetic scenario
Seed 5 fictional service types, 3 technician calendars, 30 days of slots with fixed timezone/date reference, and 15 synthetic dialog transcripts including corrections, interruptions, unavailable slot, ambiguous time, cancellation and duplicate confirmation. Development 10, held-out 5. Generate optional self-created short synthetic audio fixtures when licensing permits; never use real customer recordings.

Add a seed script or small auditable generated assets to the repository. Use fixed random seed and fixed scenario reference date/time; preserve schema/format, stable IDs, label provenance and version/hash. Never depend on another project, private data, employer data, or downloaded customer data. Document the generating assumptions and known synthetic bias. Keep dev/holdout isolated; do not tune prompts against holdout. Make setup work with no API keys. If generated data are ignored, regenerate them on clean start.

## Evaluation protocol and proposed targets
Test dialog task success, confirmed-field accuracy, no-write-before-confirm and double-booking prevention. Track interruption handling in real audio tests; report p50/p95 end-of-turn-to-first-audio latency only from actual timestamped local/live tests, not transcript simulation. Target 100% confirmation/booking invariants; live latency goal chosen after provider benchmarking, record hardware/network.

Targets above are acceptance goals for measured runs, not achieved results. Report actual results (including underperformance). Use deterministic labels and scorers where possible, separate optional real-model execution from fixture CI; clearly label every mode. Preserve test failures for analysis and support reproducible evaluation via documented command. For each run include timestamp, dataset/version/split, sample count, implementation config, model/provider, latency, usage/cost if known, and error breakdown. Record unknown metrics as unavailable rather than zero. Do not publish or infer business-impact metrics from synthetic data.

## Required evaluation report artifacts (generate during build)
- Machine-readable metrics + per-example result artifacts (redacted; small representative outputs may be committed, large runtime output ignored).
- A readable table with denominators and actual results, comparison to the specified baseline where relevant, at least 2 failure/edge cases with discussion (or state none were observed).
- Evaluation command(s) and seed command(s) verified from project root; configuration and current dataset hash/version.
- A note explaining whether results come from live providers, local actual model inference or fixture execution and what remains unvalidated.
