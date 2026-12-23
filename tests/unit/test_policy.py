import datetime as dt

import pytest

from voicedesk.config import BrainKind
from voicedesk.domain.models import Draft, SlotOption
from voicedesk.orchestration.policy import (
    ConfirmationIntent,
    ConfirmationSource,
    classify_confirmation,
    confirmation_gate,
    normalize_utterance,
    redact,
)
from voicedesk.orchestration.state import Phase, Readback, SessionState, TransportMode, Turn


@pytest.mark.parametrize("text", ["yes", "Yes, please book it.", "yep go ahead", "that's correct", "sounds good"])
def test_plain_affirmatives(text: str) -> None:
    assert classify_confirmation(text) == ConfirmationIntent.AFFIRM


@pytest.mark.parametrize(
    ("text", "intent"),
    [
        ("no", ConfirmationIntent.DENY),
        ("yes but make it 3 pm", ConfirmationIntent.UNCLEAR),
        ("yes, actually wait", ConfirmationIntent.UNCLEAR),
        ("hmm, maybe", ConfirmationIntent.UNCLEAR),
        ("yes?", ConfirmationIntent.UNCLEAR),
        ("sure, unless it's raining", ConfirmationIntent.UNCLEAR),
        ("", ConfirmationIntent.UNCLEAR),
        ("purple", ConfirmationIntent.UNCLEAR),
        ("no, cancel it", ConfirmationIntent.DENY),
    ],
)
def test_conservative_classification(text: str, intent: ConfirmationIntent) -> None:
    assert classify_confirmation(text) == intent


def _ready_state(last_user: str = "yes") -> SessionState:
    now = dt.datetime.now(dt.UTC)
    option = SlotOption(
        slot_id="slot-x",
        service_id="svc-hvac",
        technician_id="tech-ken",
        technician_name="Ken",
        date=dt.date(2027, 1, 12),
        start="10:00",
    )
    return SessionState(
        session_id="vs_" + "a" * 32,
        mode=TransportMode.TRANSCRIPT,
        brain=BrainKind.FIXTURE,
        created_at=now,
        expires_at=now,
        phase=Phase.AWAITING_CONFIRMATION,
        draft=Draft(service_id="svc-hvac", date=option.date, slot=option, version=3),
        readback=Readback(draft_version=3, agent_turn_id="a_1"),
        turns=[
            Turn(turn_id="a_1", role="agent", text="To confirm...", t_ms=10),
            Turn(turn_id="u_2", role="user", text=last_user, t_ms=20),
        ],
    )


def test_gate_allows_verbal_yes_after_full_readback() -> None:
    assert confirmation_gate(_ready_state(), ConfirmationSource.VERBAL).allowed


@pytest.mark.parametrize(
    ("mutate", "reason"),
    [
        (lambda s: setattr(s.draft, "slot", None), "draft_incomplete"),
        (lambda s: setattr(s, "readback", None), "no_readback"),
        (lambda s: setattr(s, "phase", Phase.OFFERING), "no_readback"),
        (lambda s: setattr(s.draft, "version", 4), "readback_outdated"),
        (lambda s: setattr(s.readback, "delivered", False), "readback_interrupted"),
        (lambda s: setattr(s.turns[1], "t_ms", 5), "no_reply_after_readback"),
        (lambda s: setattr(s.turns[1], "text", "yes but later"), "not_affirmative"),
    ],
)
def test_gate_denials(mutate, reason: str) -> None:  # type: ignore[no-untyped-def]
    state = _ready_state()
    mutate(state)
    decision = confirmation_gate(state, ConfirmationSource.VERBAL)
    assert not decision.allowed
    assert decision.reason == reason


def test_ui_confirmation_requires_matching_version_but_no_readback() -> None:
    state = _ready_state()
    state.readback = None
    assert confirmation_gate(state, ConfirmationSource.UI, expected_version=3).allowed
    assert confirmation_gate(state, ConfirmationSource.UI, expected_version=2).reason == "stale_draft_version"
    assert confirmation_gate(state, ConfirmationSource.UI).reason == "stale_draft_version"


def test_redaction_and_normalization() -> None:
    assert redact("call me at 555-123-4567 or a@b.co") == "call me at [number redacted] or [email redacted]"
    assert redact("Jan 12 at 10:00") == "Jan 12 at 10:00"
    assert normalize_utterance("  hello\x00\n  there ", 100) == "hello there"
    assert normalize_utterance("x" * 50, 10) == "x" * 10
