"""Opt-in live smoke against the real Anthropic API. Costs money; skipped unless explicitly enabled.

Run: VOICEDESK_RUN_LIVE_TESTS=1 ANTHROPIC_API_KEY=... uv run pytest tests/live -m live -s
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from tests.conftest import make_settings
from voicedesk.config import BrainKind
from voicedesk.container import build_container
from voicedesk.orchestration.state import TransportMode, TurnSource

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(os.environ.get("VOICEDESK_RUN_LIVE_TESTS") != "1", reason="set VOICEDESK_RUN_LIVE_TESTS=1"),
    pytest.mark.skipif(not os.environ.get("ANTHROPIC_API_KEY"), reason="ANTHROPIC_API_KEY not set"),
]


def test_live_claude_books_only_after_confirmation(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, ANTHROPIC_API_KEY=os.environ["ANTHROPIC_API_KEY"])
    container = build_container(settings)

    async def run() -> None:
        sessions = container.sessions
        sid = sessions.create(TransportMode.TRANSCRIPT, BrainKind.CLAUDE, False).session_id
        first = await sessions.user_turn(
            sid, "Air compressor maintenance on January 12 at 8 am please.", TurnSource.TYPED
        )
        print("agent:", first.agent_turn.text)
        assert container.store.bookings(sid) == []
        state = sessions.get(sid)
        if state.readback is None:  # the model may ask a clarifying question first
            follow = await sessions.user_turn(sid, "Yes, 8 am with whoever is free.", TurnSource.TYPED)
            print("agent:", follow.agent_turn.text)
        final = await sessions.user_turn(sid, "Yes, book it.", TurnSource.TYPED)
        print("agent:", final.agent_turn.text, "| usage:", sessions.get(sid).usage)
        bookings = container.store.bookings(sid)
        assert len(bookings) == 1 and bookings[0].start == "08:00"

    asyncio.run(run())
