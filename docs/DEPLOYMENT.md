# Deployment and operations — VoiceDesk

**Status: VoiceDesk has not been deployed anywhere.** What has been verified is local runs, from source and through `docker compose` on loopback. This document covers what a deployment needs and how to operate it. VoiceDesk has no authentication and no rate limiting, so **do not expose it to the internet as is**.

## Components

| Process | Image or command | Port | State |
|---|---|---|---|
| API | `Dockerfile` (`voicedesk api`) | 8108 | SQLite in `VOICEDESK_RUNTIME_DIR` (volume `runtime` in compose) |
| UI | `frontend/Dockerfile` (Next.js standalone `node server.js`) | 3108 | stateless |
| LiveKit worker (optional) | same image as the API, `voicedesk worker start` (compose profile `livekit`) | outbound only | stateless; it calls the API |

Runtime requirements: Python 3.12 and uv 0.13 (or the image), Node ≥ 20.9 for the UI build (images use Node 24). Outbound HTTPS to the Anthropic API is needed only if the Claude brain is enabled, and outbound WSS to LiveKit only for the worker.

## Local container run (verified 2026-12-23, Docker 29.4 / Compose 5.1)

```bash
cp .env.example .env            # optional; fixture mode needs nothing
docker compose up --build -d --wait
curl -fsS http://127.0.0.1:8108/readyz
open http://127.0.0.1:3108
docker compose logs -f api
docker compose down              # keep data;  add -v to delete the runtime volume
```

What was checked:
- Both containers become `healthy`.
- The API runs as uid 999 (`app`) and the UI as the `node` user.
- Ports are published on 127.0.0.1 only.
- The Playwright smoke test passes against the stack.

`NEXT_PUBLIC_VOICEDESK_API_URL` is inlined into the browser bundle **at build time** (a compose build arg). It must be the URL the *browser* uses to reach the API. If you change the UI origin, add it to `VOICEDESK_CORS_ORIGINS`.

## Health and readiness

| Endpoint | Meaning | Used by |
|---|---|---|
| `GET /healthz` | The process is up | liveness |
| `GET /readyz` | The committed fixtures match their manifest hashes and the database was seeded from that same catalog; returns the dataset version and active session count | Docker `HEALTHCHECK`, compose `depends_on: service_healthy`, CI |
| UI `GET /` | The Next server responds | UI `HEALTHCHECK` |

## Data and migrations

- On start, the API seeds the database if it is missing (verified fixtures → SQLite). `voicedesk seed` does the same explicitly and fails on fixture drift.
- Bookings and events are demo data. To reset, delete the runtime directory or volume.
- The schema is created idempotently on start. There is no migration framework: a schema change means a new database, which is acceptable for synthetic data.
- Sessions live in process memory with snapshots in SQLite. After a restart, sessions that were active are marked `ended` (`server_restart`). **Run exactly one API replica.** Scaling out would need a shared session store and sticky SSE.

## Rollback

Images are built from the repository. Roll back by redeploying the previous image tag or commit; the database stays compatible for as long as the schema has not changed. If a release changes the schema, roll back together with a fresh runtime volume. All data is synthetic.

## Logs and privacy

- Logs are structured stdout via uvicorn and the app logger.
- Caller text is redacted (digit runs and emails) before it is stored or sent to a model.
- No audio is stored.
- Secrets are never logged.
- No hosted tracing is configured.

## Live verification checklist

None of these has been run yet. Each needs credentials and may incur cost, so each needs explicit approval.

1. **Claude brain.** Set `ANTHROPIC_API_KEY` in `.env`.
   - `VOICEDESK_RUN_LIVE_TESTS=1 uv run pytest tests/live -m live -s` makes one short dialogue, using a few thousand tokens.
   - `uv run voicedesk eval --brain claude --split dev` runs 10 dialogues, bounded by the per-session token budget. Holdout runs once, at the end only.
   - Record the model, date, results, latency and the usage the API reported in `docs/EVALUATION_REPORT.md`.
2. **LiveKit streaming.** Set `LIVEKIT_URL`, `LIVEKIT_API_KEY` and `LIVEKIT_API_SECRET`. Make sure the project has inference access for `VOICEDESK_LIVEKIT_STT` and `VOICEDESK_LIVEKIT_TTS`.
   - Run `uv run voicedesk api` and `uv run voicedesk worker dev`.
   - In the UI, choose *LiveKit streaming*, speak, interrupt the agent and confirm a booking.
   - The worker posts EOU delay, transcription delay and TTS TTFB to `/latency`, and they appear in the Insights panel.
3. **Browser voice latency.** In Chrome, choose *Talk in the browser* and run about 20 turns. Record the Insights panel's *End of turn → first audio* p50 and p95, plus the hardware and network.

## Before any public deployment (not done)

- Authentication, per-IP and per-session rate limits, and a CAPTCHA or similar in front of session creation.
- HTTPS termination, a strict CORS origin, and a reverse proxy that passes SSE unbuffered.
- A secret manager instead of `.env`, and spending caps on the Anthropic and LiveKit accounts.
- A shared session store if more than one API replica is needed.
