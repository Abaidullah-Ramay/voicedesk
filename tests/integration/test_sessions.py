"""Session service behaviour: barge-in, interrupted read-backs, failures, limits and lifecycle."""

from __future__ import annotations

import asyncio
import datetime as dt
from pathlib import Path

import pytest

from tests.conftest import make_settings
from voicedesk.config import BrainKind
from voicedesk.container import Container, build_container
from voicedesk.domain.errors import (
    ConfirmationRejected,
    InvalidInput,
    LimitExceeded,
    ProviderUnavailable,
    SessionEnded,
)
from voicedesk.orchestration.brain import BrainReply
from voicedesk.orchestration.state import TransportMode, TurnSource
from voicedesk.orchestration.tools import BookingTools, TurnToolContext
from voicedesk.services.sessions import PROVIDER_ERROR_REPLY, TIMEOUT_REPLY, Superseded

DEMO = [
    "I need a forklift safety inspection on Wednesday morning.",
    "Actually, can we do Thursday instead? Around ten.",
]


class SlowBrain:
    """Blocks until released; lets tests overlap turns deterministically."""

    name = "slow"

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def respond(self, ctx: TurnToolContext, user_text: str, tools: BookingTools) -> BrainReply:
        self.started.set()
        await self.release.wait()
        return BrainReply(text=f"echo {user_text}")

    def forget(self, session_id: str) -> None:
        return None


class FailingBrain:
    name = "failing"

    async def respond(self, ctx: TurnToolContext, user_text: str, tools: BookingTools) -> BrainReply:
        raise ProviderUnavailable("upstream down")

    def forget(self, session_id: str) -> None:
        return None


def _with_brain(tmp_path: Path, brain: object, **overrides: object) -> Container:
    return build_container(make_settings(tmp_path, **overrides), extra_brains={BrainKind.CLAUDE: brain})  # type: ignore[dict-item]


def test_main_demo_flow_books_only_after_yes(container: Container) -> None:
    async def run() -> None:
        sessions = container.sessions
        sid = sessions.create(TransportMode.TRANSCRIPT, BrainKind.FIXTURE, False).session_id
        for utterance in DEMO:
            await sessions.user_turn(sid, utterance, TurnSource.TYPED)
            assert container.store.bookings(sid) == []
        state = sessions.get(sid)
        assert state.readback is not None and state.draft.slot is not None
        assert state.draft.slot.date == dt.date(2027, 1, 7) and state.draft.slot.start == "10:00"
        outcome = await sessions.user_turn(sid, "Yes, book it.", TurnSource.TYPED)
        assert "confirmation code" in outcome.agent_turn.text
        assert len(container.store.bookings(sid)) == 1

    asyncio.run(run())


def test_interrupted_readback_blocks_the_next_yes(container: Container) -> None:
    async def run() -> None:
        sessions = container.sessions
        sid = sessions.create(TransportMode.TRANSCRIPT, BrainKind.FIXTURE, False).session_id
        reply = await sessions.user_turn(sid, "Generator load test on January 8 at 1 pm.", TurnSource.TYPED)
        span = reply.agent_turn.readback_span
        assert span is not None
        sessions.interrupt(sid, reply.agent_turn.turn_id, span[0] + 3)
        assert sessions.get(sid).readback.delivered is False  # type: ignore[union-attr]
        again = await sessions.user_turn(sid, "Yes.", TurnSource.TYPED)
        assert container.store.bookings(sid) == []
        assert again.agent_turn.readback_span is not None  # read back again instead of booking
        events = [e["type"] for e in container.store.events(sid)]
        assert "readback.invalidated" in events and "booking.rejected" in events
        await sessions.user_turn(sid, "Yes.", TurnSource.TYPED)
        assert len(container.store.bookings(sid)) == 1

    asyncio.run(run())


def test_interrupt_after_full_playback_changes_nothing(container: Container) -> None:
    async def run() -> None:
        sessions = container.sessions
        sid = sessions.create(TransportMode.TRANSCRIPT, BrainKind.FIXTURE, False).session_id
        reply = await sessions.user_turn(sid, "Generator load test on January 8 at 1 pm.", TurnSource.TYPED)
        sessions.interrupt(sid, reply.agent_turn.turn_id, 10_000)
        state = sessions.get(sid)
        assert state.readback.delivered and not state.turns[-1].interrupted  # type: ignore[union-attr]

    asyncio.run(run())


def test_barge_in_cancels_stale_generation(tmp_path: Path) -> None:
    brain = SlowBrain()
    cont = _with_brain(tmp_path, brain)

    async def run() -> None:
        sessions = cont.sessions
        sid = sessions.create(TransportMode.TRANSCRIPT, BrainKind.CLAUDE, False).session_id
        first = asyncio.create_task(sessions.user_turn(sid, "first thing", TurnSource.SPEECH))
        await brain.started.wait()
        brain.started.clear()
        second = asyncio.create_task(sessions.user_turn(sid, "second thing", TurnSource.SPEECH))
        with pytest.raises(Superseded):
            await first
        await brain.started.wait()
        brain.release.set()
        outcome = await second
        assert outcome.agent_turn.text == "echo second thing"
        turns = sessions.get(sid).turns
        assert [t.superseded for t in turns if t.role == "user"] == [True, False]
        assert sum(1 for t in turns if t.role == "agent") == 1
        assert "agent.turn_cancelled" in [e["type"] for e in cont.store.events(sid)]

    asyncio.run(run())


def test_turn_timeout_and_provider_failure_degrade_safely(tmp_path: Path) -> None:
    async def run() -> None:
        slow = _with_brain(tmp_path / "a", SlowBrain(), turn_timeout_seconds=0.05)
        sid = slow.sessions.create(TransportMode.TRANSCRIPT, BrainKind.CLAUDE, False).session_id
        assert (await slow.sessions.user_turn(sid, "hello", TurnSource.TYPED)).agent_turn.text == TIMEOUT_REPLY

        failing = _with_brain(tmp_path / "b", FailingBrain())
        sid = failing.sessions.create(TransportMode.TRANSCRIPT, BrainKind.CLAUDE, False).session_id
        assert (
            await failing.sessions.user_turn(sid, "hello", TurnSource.TYPED)
        ).agent_turn.text == PROVIDER_ERROR_REPLY
        assert "provider.error" in [e["type"] for e in failing.store.events(sid)]

    asyncio.run(run())


def test_input_validation_and_limits(tmp_path: Path) -> None:
    cont = build_container(
        make_settings(tmp_path, max_turns_per_session=2, max_active_sessions=1, max_utterance_chars=50)
    )

    async def run() -> None:
        sessions = cont.sessions
        sid = sessions.create(TransportMode.TRANSCRIPT, BrainKind.FIXTURE, False).session_id
        with pytest.raises(LimitExceeded):
            sessions.create(TransportMode.TRANSCRIPT, BrainKind.FIXTURE, False)
        with pytest.raises(InvalidInput):
            await sessions.user_turn(sid, "   ", TurnSource.TYPED)
        with pytest.raises(InvalidInput):
            await sessions.user_turn(sid, "x" * 51, TurnSource.TYPED)
        await sessions.user_turn(sid, "hi", TurnSource.TYPED)
        await sessions.user_turn(sid, "hi", TurnSource.TYPED)
        with pytest.raises(LimitExceeded):
            await sessions.user_turn(sid, "hi", TurnSource.TYPED)

    asyncio.run(run())


def test_voice_modes_require_consent_and_unconfigured_brains_fail(container: Container) -> None:
    with pytest.raises(InvalidInput):
        container.sessions.create(TransportMode.BROWSER_VOICE, BrainKind.FIXTURE, False)
    with pytest.raises(ProviderUnavailable):
        container.sessions.create(TransportMode.TRANSCRIPT, BrainKind.CLAUDE, False)
    assert container.sessions.create(TransportMode.BROWSER_VOICE, BrainKind.FIXTURE, True).microphone_consent


def test_ui_confirm_stale_version_is_rejected(container: Container) -> None:
    async def run() -> None:
        sessions = container.sessions
        sid = sessions.create(TransportMode.TRANSCRIPT, BrainKind.FIXTURE, False).session_id
        await sessions.user_turn(sid, "Compressor maintenance on January 12 at 8 am", TurnSource.TYPED)
        version = sessions.get(sid).draft.version
        with pytest.raises(ConfirmationRejected):
            sessions.confirm_from_ui(sid, version - 1)
        assert container.store.bookings(sid) == []
        sessions.confirm_from_ui(sid, version)
        sessions.confirm_from_ui(sid, version)  # double click
        assert len(container.store.bookings(sid)) == 1

    asyncio.run(run())


def test_end_and_expiry_release_sessions(tmp_path: Path) -> None:
    cont = build_container(make_settings(tmp_path, session_ttl_seconds=30))

    async def run() -> None:
        sessions = cont.sessions
        sid = sessions.create(TransportMode.TRANSCRIPT, BrainKind.FIXTURE, False).session_id
        ended = await sessions.end(sid)
        assert ended.status == "ended" and sessions.active_count() == 0
        assert (await sessions.end(sid)).status == "ended"  # idempotent
        with pytest.raises(SessionEnded):
            await sessions.user_turn(sid, "hello", TurnSource.TYPED)

        sid2 = sessions.create(TransportMode.TRANSCRIPT, BrainKind.FIXTURE, False).session_id
        sessions.get(sid2).expires_at = dt.datetime.now(dt.UTC) - dt.timedelta(seconds=1)
        assert await sessions.sweep_expired() == 1
        assert sessions.get(sid2).ended_reason == "session_ttl"

    asyncio.run(run())


def test_pii_is_redacted_before_storage(container: Container) -> None:
    async def run() -> None:
        sid = container.sessions.create(TransportMode.TRANSCRIPT, BrainKind.FIXTURE, False).session_id
        await container.sessions.user_turn(sid, "my number is 555 123 4567, forklift please", TurnSource.TYPED)
        stored = container.sessions.get(sid).turns[0].text
        assert "4567" not in stored and "[number redacted]" in stored
        assert all("4567" not in str(e["payload"]) for e in container.store.events(sid))

    asyncio.run(run())
