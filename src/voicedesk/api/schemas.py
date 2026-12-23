"""HTTP request/response contracts. Validation here is the first boundary; services re-validate semantics."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from voicedesk.config import BrainKind
from voicedesk.orchestration.policy import ConfirmationSource, confirmation_gate
from voicedesk.orchestration.state import SessionState, TransportMode, Turn, TurnSource

SESSION_ID_PATTERN = r"^vs_[0-9a-f]{32}$"
TURN_ID_PATTERN = r"^a_[0-9a-f]{8}$"


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateSessionRequest(StrictModel):
    mode: TransportMode = TransportMode.TRANSCRIPT
    brain: BrainKind | None = None
    microphone_consent: bool = Field(False, description="Required (true) for browser_voice and livekit modes.")


class LiveKitJoin(BaseModel):
    url: str
    room: str
    token: str
    expires_in: int


class SessionView(BaseModel):
    """Session state plus derived, UI-friendly flags. Never contains secrets."""

    session: SessionState
    verbal_confirmation_ready: bool
    ui_confirmation_ready: bool
    livekit: LiveKitJoin | None = None

    @classmethod
    def of(cls, state: SessionState, livekit: dict[str, Any] | None = None) -> SessionView:
        return cls(
            session=state,
            verbal_confirmation_ready=state.booking is None
            and state.readback is not None
            and state.readback.delivered
            and state.readback.draft_version == state.draft.version,
            ui_confirmation_ready=state.booking is None
            and confirmation_gate(state, ConfirmationSource.UI, expected_version=state.draft.version).allowed,
            livekit=LiveKitJoin(**livekit) if livekit else None,
        )


class TurnRequest(StrictModel):
    # Hard cap at the HTTP layer; the configurable, lower limit is enforced by the service.
    text: str = Field(min_length=1, max_length=4000)
    source: TurnSource = TurnSource.TYPED


class TurnResponse(BaseModel):
    user_turn: Turn
    agent_turn: Turn
    view: SessionView


class InterruptRequest(StrictModel):
    agent_turn_id: str = Field(pattern=TURN_ID_PATTERN)
    spoken_chars: int = Field(ge=0, le=100_000)


class ConfirmRequest(StrictModel):
    draft_version: int = Field(ge=0)


class LatencyRequest(StrictModel):
    agent_turn_id: str | None = Field(None, pattern=TURN_ID_PATTERN)
    source: Literal["browser_audio", "livekit_metrics"]
    metrics: dict[str, float] = Field(max_length=12)


class EndRequest(StrictModel):
    reason: str = Field("user_ended", pattern=r"^[a-z_]{1,32}$")


class ErrorBody(BaseModel):
    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class ErrorEnvelope(BaseModel):
    error: ErrorBody
