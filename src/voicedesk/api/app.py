"""FastAPI application: session signaling, turns, barge-in, confirmation, events (SSE), catalog and probes.

Simulation boundary: there is no user authentication in this demo. A session id is an unguessable 128-bit
capability (``vs_`` + 32 hex chars) that is validated on every route; bookings are simulated rows in a local
SQLite file. Run a single API process: active session state lives in that process's memory.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import FastAPI, Path, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.sse import EventSourceResponse, ServerSentEvent

from voicedesk.api.errors import install_error_handlers
from voicedesk.api.schemas import (
    SESSION_ID_PATTERN,
    ConfirmRequest,
    CreateSessionRequest,
    EndRequest,
    ErrorEnvelope,
    InterruptRequest,
    LatencyRequest,
    SessionView,
    TurnRequest,
    TurnResponse,
)
from voicedesk.catalog.seed import verify_fixtures
from voicedesk.config import Settings, get_settings
from voicedesk.container import Container, build_container
from voicedesk.domain.errors import InvalidInput
from voicedesk.domain.models import APPOINTMENT_WINDOWS
from voicedesk.orchestration.state import TransportMode

log = logging.getLogger(__name__)

SessionId = Annotated[str, Path(pattern=SESSION_ID_PATTERN, description="vs_ + 32 hex chars")]
ERRORS: dict[int | str, dict[str, Any]] = {code: {"model": ErrorEnvelope} for code in (404, 409, 422, 429, 503)}
SSE_POLL_SECONDS = 0.25
SSE_MAX_SECONDS = 20 * 60


def create_app(container: Container | None = None, settings: Settings | None = None) -> FastAPI:
    settings = settings or (container.settings if container else get_settings())

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.container = container or build_container(settings)
        sweeper = asyncio.create_task(_sweep_forever(app.state.container, settings.cleanup_interval_seconds))
        try:
            yield
        finally:
            sweeper.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await sweeper
            await app.state.container.sessions.shutdown()

    app = FastAPI(
        title="VoiceDesk API",
        version="0.1.0",
        description="Real-time voice booking assistant for fictional equipment-service appointments.",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type"],
    )
    install_error_handlers(app)

    def c(request: Request) -> Container:
        container_: Container = request.app.state.container
        return container_

    # ------------------------------------------------------------- probes
    @app.get("/healthz", tags=["ops"])
    async def healthz() -> dict[str, str]:
        """Liveness: the process is serving requests."""
        return {"status": "ok"}

    @app.get("/readyz", tags=["ops"], responses={503: {"model": ErrorEnvelope}})
    async def readyz(request: Request) -> Any:
        """Readiness: seeded DB matches the committed, hash-verified fixtures."""
        from voicedesk.api.errors import error_response

        cont = c(request)
        try:
            manifest = verify_fixtures(cont.settings.fixtures_dir)
            meta = cont.store.meta()
        except Exception as exc:  # any failure here (drift, missing DB, IO) means not ready
            return error_response(503, "not_ready", str(exc)[:200])
        if meta["catalog_sha256"] != manifest["files"]["catalog.json"]:
            return error_response(503, "not_ready", "database seeded from a different catalog; run `voicedesk seed`")
        return {
            "status": "ready",
            "dataset_version": meta["dataset_version"],
            "active_sessions": cont.sessions.active_count(),
        }

    # ------------------------------------------------------------- config
    @app.get("/config", tags=["catalog"])
    async def public_config(request: Request) -> dict[str, Any]:
        """Non-secret runtime configuration for the UI: modes, brains, limits, dataset provenance."""
        cont = c(request)
        s = cont.settings
        live: dict[str, Any] | None = None
        if "claude" in cont.available_brains:
            from voicedesk.adapters.claude_brain import describe_live_config

            live = describe_live_config(s)
        return {
            "default_brain": s.default_brain.value if s.default_brain.value in cont.available_brains else "fixture",
            "brains": cont.available_brains,
            "claude": live,
            "livekit_configured": s.livekit_configured,
            "limits": {
                "max_utterance_chars": s.max_utterance_chars,
                "max_turns_per_session": s.max_turns_per_session,
                "session_ttl_seconds": s.session_ttl_seconds,
                "session_idle_seconds": s.session_idle_seconds,
                "turn_timeout_seconds": s.turn_timeout_seconds,
            },
            "dataset": cont.store.meta(),
        }

    # ------------------------------------------------------------ catalog
    @app.get("/catalog", tags=["catalog"])
    async def catalog(request: Request) -> dict[str, Any]:
        cont = c(request)
        return {
            "fictional": True,
            "meta": cont.store.meta(),
            "appointment_windows": list(APPOINTMENT_WINDOWS),
            "last_bookable_date": cont.tools.last_date.isoformat(),
            "services": [s.model_dump() for s in cont.store.services()],
            "technicians": [t.model_dump() for t in cont.store.technicians()],
        }

    @app.get("/availability", tags=["catalog"], responses=ERRORS)
    async def availability(
        request: Request,
        service_id: Annotated[str, Query(pattern=r"^svc-[a-z]+$")],
        date: dt.date,
    ) -> dict[str, Any]:
        """Read-only view of open windows on one day (for the UI calendar panel). Advisory, not a hold."""
        cont = c(request)
        if not (cont.tools.reference_date <= date <= cont.tools.last_date):
            raise InvalidInput("date outside the bookable range", date=date.isoformat())
        options = cont.store.open_options(service_id, date, date, APPOINTMENT_WINDOWS)
        return {
            "service_id": service_id,
            "date": date.isoformat(),
            "options": [o.model_dump(mode="json") for o in options],
        }

    # ------------------------------------------------------------ sessions
    @app.post("/voice/sessions", status_code=201, tags=["voice"], responses=ERRORS)
    async def create_session(request: Request, body: CreateSessionRequest) -> SessionView:
        cont = c(request)
        brain = body.brain or cont.settings.default_brain
        livekit: dict[str, Any] | None = None
        if body.mode == TransportMode.LIVEKIT:
            from voicedesk.voice.livekit_token import ensure_livekit_available

            ensure_livekit_available(cont.settings)  # fail before creating a session that cannot connect
        state = cont.sessions.create(body.mode, brain, body.microphone_consent)
        if body.mode == TransportMode.LIVEKIT:
            from voicedesk.voice.livekit_token import mint_caller_token

            livekit = mint_caller_token(cont.settings, state.session_id)  # returned once, never stored
        return SessionView.of(state, livekit)

    @app.get("/voice/sessions/{session_id}", tags=["voice"], responses=ERRORS)
    async def get_session(request: Request, session_id: SessionId) -> SessionView:
        return SessionView.of(c(request).sessions.get(session_id))

    @app.post("/voice/sessions/{session_id}/turns", tags=["voice"], responses=ERRORS)
    async def post_turn(request: Request, session_id: SessionId, body: TurnRequest) -> TurnResponse:
        """Submit one final user utterance (typed, browser-transcribed or LiveKit-transcribed)."""
        outcome = await c(request).sessions.user_turn(session_id, body.text, body.source)
        return TurnResponse(
            user_turn=outcome.user_turn, agent_turn=outcome.agent_turn, view=SessionView.of(outcome.state)
        )

    @app.post("/voice/sessions/{session_id}/interrupt", tags=["voice"], responses=ERRORS)
    async def interrupt(request: Request, session_id: SessionId, body: InterruptRequest) -> SessionView:
        """Barge-in: the caller cut off agent turn ``agent_turn_id`` after ``spoken_chars`` were heard."""
        return SessionView.of(c(request).sessions.interrupt(session_id, body.agent_turn_id, body.spoken_chars))

    @app.post("/voice/sessions/{session_id}/confirm", tags=["voice"], responses=ERRORS)
    async def confirm(request: Request, session_id: SessionId, body: ConfirmRequest) -> TurnResponse:
        """Trusted on-screen confirmation of a specific draft version."""
        outcome = c(request).sessions.confirm_from_ui(session_id, body.draft_version)
        return TurnResponse(
            user_turn=outcome.user_turn, agent_turn=outcome.agent_turn, view=SessionView.of(outcome.state)
        )

    @app.post("/voice/sessions/{session_id}/latency", status_code=204, tags=["voice"], responses=ERRORS)
    async def latency(request: Request, session_id: SessionId, body: LatencyRequest) -> None:
        """Client/worker-measured audio timings (display + evaluation only)."""
        c(request).sessions.record_latency(session_id, body.agent_turn_id, body.source, body.metrics)

    @app.post("/voice/sessions/{session_id}/end", tags=["voice"], responses=ERRORS)
    async def end_session(request: Request, session_id: SessionId, body: EndRequest | None = None) -> SessionView:
        return SessionView.of(await c(request).sessions.end(session_id, (body or EndRequest()).reason))

    @app.get("/voice/sessions/{session_id}/events.json", tags=["voice"], responses=ERRORS)
    async def events_json(
        request: Request, session_id: SessionId, after: Annotated[int, Query(ge=0)] = 0
    ) -> dict[str, Any]:
        cont = c(request)
        cont.sessions.get(session_id)  # 404 for unknown ids
        return {"events": cont.store.events(session_id, after)}

    @app.get(
        "/voice/sessions/{session_id}/events", response_class=EventSourceResponse, tags=["voice"], responses=ERRORS
    )
    async def events_stream(
        request: Request, session_id: SessionId, after: Annotated[int, Query(ge=0)] = 0
    ) -> AsyncIterator[ServerSentEvent]:
        """Server-sent events for one session. Ends shortly after the session ends."""
        cont = c(request)
        cont.sessions.get(session_id)
        cursor = after
        loop = asyncio.get_running_loop()
        deadline = loop.time() + SSE_MAX_SECONDS
        while loop.time() < deadline:
            if await request.is_disconnected():
                return
            batch = cont.store.events(session_id, cursor)
            for event in batch:
                cursor = event["seq"]
                yield ServerSentEvent(data=event, id=str(event["seq"]))
                if event["type"] == "session.ended":
                    return
            await asyncio.sleep(SSE_POLL_SECONDS)

    return app


async def _sweep_forever(container: Container, interval: float) -> None:
    while True:
        await asyncio.sleep(interval)
        try:
            ended = await container.sessions.sweep_expired()
            if ended:
                log.info("ended %d expired sessions", ended)
        except Exception:  # keep the sweeper alive; failures are logged, not swallowed silently
            log.exception("session sweep failed")
