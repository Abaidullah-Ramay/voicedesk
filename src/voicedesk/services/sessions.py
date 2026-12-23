"""Voice session use cases: create, run a user turn, barge-in, UI confirmation, latency reports, end, expiry.

Concurrency model (single API process, asyncio):
* Turns for one session are serialized by a per-session ``asyncio.Lock``.
* A new user turn that arrives while the previous turn is still being generated *cancels* that stale
  generation first (barge-in during "thinking"). The cancelled user turn is kept and marked ``superseded``.
* Interrupts and UI confirmations contain no ``await`` and therefore run atomically on the event loop.
* Active session state lives in memory; every change is also snapshotted to SQLite together with an
  append-only event log, so ended sessions stay inspectable and a restart ends orphaned sessions cleanly.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import logging
import secrets
import time
from dataclasses import dataclass
from typing import Any

from voicedesk.adapters.store import BookingStore
from voicedesk.config import BrainKind, Settings
from voicedesk.domain.errors import (
    BudgetExceeded,
    ConfirmationRejected,
    InvalidInput,
    LimitExceeded,
    NotFound,
    ProviderUnavailable,
    SessionEnded,
    VoiceDeskError,
)
from voicedesk.orchestration.brain import BrainReply, DialogueBrain
from voicedesk.orchestration.policy import ConfirmationSource, normalize_utterance, redact
from voicedesk.orchestration.state import (
    LatencyRecord,
    SessionState,
    TransportMode,
    Turn,
    TurnSource,
)
from voicedesk.orchestration.tools import BookingTools, TurnToolContext

log = logging.getLogger(__name__)

SESSION_ID_PREFIX = "vs_"
PROVIDER_ERROR_REPLY = "Sorry, I'm having trouble reaching the assistant service right now. Nothing has been booked."
TIMEOUT_REPLY = "Sorry, that took too long on my side. Nothing has been booked. Could you say that again?"
BUDGET_REPLY = "This demo session has reached its usage limit. Nothing further will be booked; please start a new call."


class Superseded(VoiceDeskError):
    """The turn's reply was cancelled because the caller spoke again (barge-in)."""

    code = "superseded"
    status = 409


@dataclass
class SessionRuntime:
    state: SessionState
    t0: float
    lock: asyncio.Lock
    brain: DialogueBrain
    inflight: asyncio.Task[TurnOutcome] | None = None

    def clock_ms(self) -> float:
        return round((time.perf_counter() - self.t0) * 1000, 3)


@dataclass
class TurnOutcome:
    user_turn: Turn
    agent_turn: Turn
    state: SessionState


class SessionService:
    def __init__(
        self,
        settings: Settings,
        store: BookingStore,
        tools: BookingTools,
        brains: dict[BrainKind, DialogueBrain],
    ) -> None:
        self.settings = settings
        self.store = store
        self.tools = tools
        self.brains = brains
        self._sessions: dict[str, SessionRuntime] = {}

    # ---------------------------------------------------------------- create
    def create(self, mode: TransportMode, brain_kind: BrainKind, microphone_consent: bool) -> SessionState:
        if mode != TransportMode.TRANSCRIPT and not microphone_consent:
            raise InvalidInput("voice modes require explicit microphone consent", mode=mode.value)
        brain = self.brains.get(brain_kind)
        if brain is None:
            raise ProviderUnavailable(
                f"the '{brain_kind.value}' brain is not configured on this server", brain=brain_kind.value
            )
        if len(self._sessions) >= self.settings.max_active_sessions:
            raise LimitExceeded("too many active sessions; try again shortly", limit=self.settings.max_active_sessions)
        now = dt.datetime.now(dt.UTC)
        state = SessionState(
            session_id=SESSION_ID_PREFIX + secrets.token_hex(16),
            mode=mode,
            brain=brain_kind,
            created_at=now,
            expires_at=now + dt.timedelta(seconds=self.settings.session_ttl_seconds),
            last_activity=now,
            microphone_consent=microphone_consent,
        )
        rt = SessionRuntime(state=state, t0=time.perf_counter(), lock=asyncio.Lock(), brain=brain)
        self._sessions[state.session_id] = rt
        self._emit(rt, "session.created", {"mode": mode.value, "brain": brain_kind.value})
        self._persist(rt)
        return state

    # ------------------------------------------------------------------ read
    def get(self, session_id: str) -> SessionState:
        rt = self._sessions.get(session_id)
        if rt is not None:
            return rt.state
        snapshot = self.store.load_session_snapshot(session_id)
        if snapshot is None:
            raise NotFound("unknown session", session_id=session_id)
        state = SessionState.model_validate_json(snapshot)
        if state.status == "active":  # orphaned by a restart; the DB row was already marked ended
            state.status, state.ended_reason = "ended", "server_restart"
        return state

    def active_count(self) -> int:
        return len(self._sessions)

    def _active(self, session_id: str) -> SessionRuntime:
        rt = self._sessions.get(session_id)
        if rt is None:
            if self.store.load_session_snapshot(session_id) is not None:
                raise SessionEnded("this session has ended", session_id=session_id)
            raise NotFound("unknown session", session_id=session_id)
        return rt

    # ----------------------------------------------------------------- turns
    async def user_turn(self, session_id: str, text: str, source: TurnSource) -> TurnOutcome:
        rt = self._active(session_id)
        raw = text or ""
        if len(raw) > self.settings.max_utterance_chars:
            raise InvalidInput("utterance too long", max_chars=self.settings.max_utterance_chars)
        cleaned = normalize_utterance(raw, self.settings.max_utterance_chars)
        if not cleaned:
            raise InvalidInput("utterance is empty")
        if rt.state.user_turn_count() >= self.settings.max_turns_per_session:
            raise LimitExceeded("turn limit for this session reached", limit=self.settings.max_turns_per_session)

        if rt.inflight is not None and not rt.inflight.done():
            rt.inflight.cancel()
            with contextlib.suppress(asyncio.CancelledError, VoiceDeskError):
                await rt.inflight

        task = asyncio.create_task(self._run_turn(rt, cleaned, source))
        rt.inflight = task
        # asyncio.wait never raises the task's CancelledError into *this* coroutine, so a superseded turn
        # is distinguishable from this request itself being cancelled.
        await asyncio.wait({task})
        if task.cancelled():
            raise Superseded("a newer utterance replaced this turn before the reply was ready")
        return task.result()

    async def _run_turn(self, rt: SessionRuntime, text: str, source: TurnSource) -> TurnOutcome:
        async with rt.lock:
            state = rt.state
            started = time.perf_counter()
            user_turn = Turn(
                turn_id="u_" + secrets.token_hex(4), role="user", text=redact(text), t_ms=rt.clock_ms(), source=source
            )
            state.turns.append(user_turn)
            state.last_activity = dt.datetime.now(dt.UTC)
            self._emit(rt, "user.turn", {"turn_id": user_turn.turn_id, "text": user_turn.text, "source": source})

            agent_turn_id = "a_" + secrets.token_hex(4)
            ctx = TurnToolContext(state=state, turn_id=agent_turn_id, clock_ms=rt.clock_ms, emit=self._emitter(rt))
            try:
                reply = await asyncio.wait_for(
                    rt.brain.respond(ctx, user_turn.text, self.tools), timeout=self.settings.turn_timeout_seconds
                )
            except asyncio.CancelledError:
                user_turn.superseded = True
                self._emit(rt, "agent.turn_cancelled", {"user_turn_id": user_turn.turn_id, "reason": "barge_in"})
                self._persist(rt)
                raise
            except TimeoutError:
                reply = BrainReply(text=TIMEOUT_REPLY, error_code="turn_timeout")
            except BudgetExceeded:
                reply = BrainReply(text=BUDGET_REPLY, error_code="budget_exceeded")
            except ProviderUnavailable as exc:
                reply = BrainReply(text=PROVIDER_ERROR_REPLY, error_code=exc.code)
                self._emit(rt, "provider.error", {"message": exc.message, **exc.details})

            spoken = reply.text.strip()
            readback_span: tuple[int, int] | None = None
            if ctx.readback_requested and state.draft.complete and reply.error_code is None:
                # The read-back is server-authored so the caller hears exactly what would be booked.
                readback = self.tools.readback_text(state)
                prefix = f"{spoken} " if spoken else ""
                readback_span = (len(prefix), len(prefix) + len(readback))
                spoken = prefix + readback
                self.tools.mark_readback(state, agent_turn_id)

            processing_ms = round((time.perf_counter() - started) * 1000, 3)
            agent_turn = Turn(
                turn_id=agent_turn_id,
                role="agent",
                text=spoken,
                t_ms=rt.clock_ms(),
                readback_span=readback_span,
                processing_ms=processing_ms,
            )
            state.turns.append(agent_turn)
            self._account_usage(state, reply)
            state.latency.append(
                LatencyRecord(
                    agent_turn_id=agent_turn_id,
                    source="server",
                    metrics={"server_processing_ms": processing_ms, "tool_calls": float(len(ctx.calls))},
                    t_ms=agent_turn.t_ms,
                )
            )
            self._emit(
                rt,
                "agent.reply",
                {
                    "turn_id": agent_turn_id,
                    "text": spoken,
                    "readback_span": readback_span,
                    "processing_ms": processing_ms,
                    "brain": rt.brain.name,
                    "model": reply.model,
                    "error_code": reply.error_code,
                },
            )
            if readback_span is not None:
                self._emit(
                    rt, "confirmation.requested", {"draft_version": state.draft.version, "turn_id": agent_turn_id}
                )
            self._persist(rt)
            return TurnOutcome(user_turn=user_turn, agent_turn=agent_turn, state=state)

    def _account_usage(self, state: SessionState, reply: BrainReply) -> None:
        if not reply.llm_calls:
            return
        usage = state.usage
        usage.llm_calls += reply.llm_calls
        usage.input_tokens += reply.input_tokens
        usage.output_tokens += reply.output_tokens
        usage.estimated_cost_usd = round(
            usage.input_tokens / 1e6 * self.settings.claude_price_input_per_mtok
            + usage.output_tokens / 1e6 * self.settings.claude_price_output_per_mtok,
            6,
        )

    # ------------------------------------------------------------- barge-in
    def interrupt(self, session_id: str, agent_turn_id: str, spoken_chars: int) -> SessionState:
        """Record that the caller cut off an agent turn after ``spoken_chars`` characters were heard.

        If the cut lands inside the read-back, that read-back no longer counts: the caller did not hear the
        full details, so a following "yes" cannot confirm them.
        """
        rt = self._active(session_id)
        turn = rt.state.turn(agent_turn_id)
        if turn is None or turn.role != "agent":
            raise NotFound("unknown agent turn", turn_id=agent_turn_id)
        heard = max(0, min(spoken_chars, len(turn.text)))
        if heard >= len(turn.text):
            return rt.state  # finished playing before the interrupt landed: nothing was cut off
        turn.interrupted = True
        turn.spoken_chars = heard
        self._emit(
            rt, "agent.interrupted", {"turn_id": agent_turn_id, "spoken_chars": heard, "total_chars": len(turn.text)}
        )
        rb = rt.state.readback
        if (
            rb is not None
            and rb.agent_turn_id == agent_turn_id
            and turn.readback_span
            and heard < turn.readback_span[1]
        ):
            rb.delivered = False
            self._emit(rt, "readback.invalidated", {"turn_id": agent_turn_id, "draft_version": rb.draft_version})
        self._persist(rt)
        return rt.state

    # ------------------------------------------------------ UI confirmation
    def confirm_from_ui(self, session_id: str, draft_version: int) -> TurnOutcome:
        """Trusted confirmation from the on-screen Confirm button for a specific draft version."""
        rt = self._active(session_id)
        state = rt.state
        agent_turn_id = "a_" + secrets.token_hex(4)
        ctx = TurnToolContext(state=state, turn_id=agent_turn_id, clock_ms=rt.clock_ms, emit=self._emitter(rt))
        result = self.tools.commit(ctx, ConfirmationSource.UI, expected_version=draft_version)
        if result.ok:
            text = f"Done! Your appointment is booked. Your confirmation code is {result.data['confirmation_code']}."
        elif result.error_code == "stale_draft_version":
            text = "The booking details changed before you confirmed. Please review the latest details."
        elif result.error_code == "slot_unavailable":
            text = "Sorry, that slot was just taken by someone else. Which other day or time would work?"
        else:
            text = "There is nothing complete to confirm yet."
        user_turn = Turn(
            turn_id="u_" + secrets.token_hex(4), role="user", text="[Confirm pressed]", t_ms=rt.clock_ms(), source="ui"
        )
        agent_turn = Turn(turn_id=agent_turn_id, role="agent", text=text, t_ms=rt.clock_ms(), processing_ms=0.0)
        state.turns.extend([user_turn, agent_turn])
        self._emit(
            rt,
            "agent.reply",
            {"turn_id": agent_turn_id, "text": text, "brain": "policy", "error_code": result.error_code},
        )
        self._persist(rt)
        if not result.ok:
            raise ConfirmationRejected(text, reason=result.error_code, draft_version=state.draft.version)
        return TurnOutcome(user_turn=user_turn, agent_turn=agent_turn, state=state)

    # -------------------------------------------------------------- latency
    def record_latency(
        self, session_id: str, agent_turn_id: str | None, source: str, metrics: dict[str, float]
    ) -> None:
        """Store client/worker-measured timings (e.g. end-of-turn -> first audio). Values are not trusted for
        anything but display and evaluation; they are bounded to sane ranges."""
        rt = self._active(session_id)
        clean = {k[:40]: round(float(v), 3) for k, v in list(metrics.items())[:12] if 0 <= float(v) <= 120_000}
        record = LatencyRecord(agent_turn_id=agent_turn_id, source=source, metrics=clean, t_ms=rt.clock_ms())
        rt.state.latency.append(record)
        self._emit(rt, "latency.measured", record.model_dump())
        self._persist(rt)

    # ------------------------------------------------------------------ end
    async def end(self, session_id: str, reason: str = "user_ended") -> SessionState:
        rt = self._sessions.get(session_id)
        if rt is None:
            return self.get(session_id)  # ending twice is idempotent
        if rt.inflight is not None and not rt.inflight.done():
            rt.inflight.cancel()
            with contextlib.suppress(asyncio.CancelledError, VoiceDeskError):
                await rt.inflight
        state = rt.state
        state.status, state.ended_reason = "ended", reason
        rt.brain.forget(session_id)
        self._emit(rt, "session.ended", {"reason": reason, "outcome": state.outcome.value})
        self._persist(rt)
        del self._sessions[session_id]
        return state

    async def sweep_expired(self) -> int:
        now = dt.datetime.now(dt.UTC)
        idle = dt.timedelta(seconds=self.settings.session_idle_seconds)
        ended = 0
        for sid, rt in list(self._sessions.items()):
            if now >= rt.state.expires_at:
                await self.end(sid, "session_ttl")
                ended += 1
            elif (
                rt.state.last_activity
                and now - rt.state.last_activity >= idle
                and not (rt.inflight and not rt.inflight.done())
            ):
                await self.end(sid, "idle_timeout")
                ended += 1
        return ended

    async def shutdown(self) -> None:
        for sid in list(self._sessions):
            await self.end(sid, "server_shutdown")

    # ------------------------------------------------------------- internal
    def _emitter(self, rt: SessionRuntime) -> Any:
        return lambda type_, payload: self._emit(rt, type_, payload)

    def _emit(self, rt: SessionRuntime, type_: str, payload: dict[str, Any]) -> None:
        self.store.append_event(rt.state.session_id, type_, rt.clock_ms(), payload)

    def _persist(self, rt: SessionRuntime) -> None:
        s = rt.state
        self.store.save_session(s.session_id, s.created_at.isoformat(), s.status, s.ended_reason, s.model_dump_json())
