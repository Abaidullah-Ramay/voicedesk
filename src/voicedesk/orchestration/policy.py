"""Confirmation policy and input hygiene. These rules live in code so no prompt or model output can bypass them.

A booking may be committed only through a *trusted confirmation event*:

* **Verbal**: the session is awaiting confirmation, a server-authored read-back of the *current* draft
  version was fully delivered (not cut off by a barge-in), the user has spoken since that read-back, and
  their latest utterance is a plain affirmative with no negation or correction markers.
* **UI button**: the operator/caller pressed Confirm for a specific draft version that matches the current
  draft (the UI shows every field on screen, so a read-back is not required).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

from voicedesk.orchestration.state import Phase, SessionState


class ConfirmationSource(StrEnum):
    VERBAL = "verbal"
    UI = "ui"


_AFFIRM = re.compile(
    r"\b(yes|yeah|yep|yup|correct|confirm(ed)?|right|sure|ok(ay)?|perfect|sounds good|book it|go ahead|"
    r"please do|do it|that works|absolutely|affirmative)\b"
)
# Any of these means the caller is not giving an unconditional yes: correcting, hesitating or refusing.
_NOT_PLAIN_YES = re.compile(
    r"\b(no|nope|not|don't|dont|wait|hold on|actually|instead|change|but|rather|cancel|wrong|"
    r"different|later|earlier|make it|move|switch|hmm|maybe|unless)\b|\?"
)


class ConfirmationIntent(StrEnum):
    AFFIRM = "affirm"
    DENY = "deny"
    UNCLEAR = "unclear"


def classify_confirmation(utterance: str) -> ConfirmationIntent:
    """Deterministic, conservative yes/no classifier. When in doubt it does NOT return AFFIRM."""
    text = utterance.lower().strip()
    if not text:
        return ConfirmationIntent.UNCLEAR
    if _NOT_PLAIN_YES.search(text):
        return ConfirmationIntent.DENY if re.search(r"\b(no|nope|cancel|wrong)\b", text) else ConfirmationIntent.UNCLEAR
    if _AFFIRM.search(text):
        return ConfirmationIntent.AFFIRM
    return ConfirmationIntent.UNCLEAR


@dataclass(frozen=True)
class GateDecision:
    allowed: bool
    reason: str  # stable code shown in tool history and used by tests

    @classmethod
    def ok(cls) -> GateDecision:
        return cls(True, "ok")

    @classmethod
    def deny(cls, reason: str) -> GateDecision:
        return cls(False, reason)


def confirmation_gate(
    state: SessionState, source: ConfirmationSource, *, expected_version: int | None = None
) -> GateDecision:
    """Decide whether the current state permits committing the draft. Pure function of state."""
    draft = state.draft
    if state.booking is not None and state.phase == Phase.BOOKED:
        # Replays of an already-committed confirmation are handled idempotently by the caller.
        return GateDecision.ok()
    if not draft.complete or draft.slot is None:
        return GateDecision.deny("draft_incomplete")

    if source == ConfirmationSource.UI:
        if expected_version is None or expected_version != draft.version:
            return GateDecision.deny("stale_draft_version")
        return GateDecision.ok()

    if state.phase != Phase.AWAITING_CONFIRMATION or state.readback is None:
        return GateDecision.deny("no_readback")
    if state.readback.draft_version != draft.version:
        return GateDecision.deny("readback_outdated")
    if not state.readback.delivered:
        return GateDecision.deny("readback_interrupted")
    last_user = state.last_user_turn()
    readback_turn = state.turn(state.readback.agent_turn_id)
    if last_user is None or readback_turn is None or last_user.t_ms < readback_turn.t_ms:
        return GateDecision.deny("no_reply_after_readback")
    if classify_confirmation(last_user.text) != ConfirmationIntent.AFFIRM:
        return GateDecision.deny("not_affirmative")
    return GateDecision.ok()


_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
# 7+ digits (allowing separators) looks like a phone/account number; times and dates are shorter.
_LONG_NUMBER = re.compile(r"\+?\d(?:[\s().-]?\d){6,}")  # starts and ends on a digit


def redact(text: str) -> str:
    """Remove PII-like content before anything is stored or sent to a provider. The demo needs none."""
    text = _EMAIL.sub("[email redacted]", text)
    return _LONG_NUMBER.sub("[number redacted]", text)


def normalize_utterance(text: str, max_chars: int) -> str:
    """Collapse whitespace and strip control characters; caller validates length beforehand."""
    cleaned = "".join(ch for ch in text if ch.isprintable() or ch in " \t\n")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:max_chars]
