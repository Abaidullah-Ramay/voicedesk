"""Per-session dialogue state. Serializable (Pydantic) so it can be snapshotted and returned by the API."""

from __future__ import annotations

import datetime as dt
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from voicedesk.config import BrainKind
from voicedesk.domain.models import Booking, Draft, SlotOption


class TransportMode(StrEnum):
    TRANSCRIPT = "transcript"  # typed turns, simulated speech playback in the UI
    BROWSER_VOICE = "browser_voice"  # Web Speech API STT + speechSynthesis TTS in the browser
    LIVEKIT = "livekit"  # LiveKit Agents worker: server-side STT/TTS, WebRTC audio


class Phase(StrEnum):
    COLLECTING = "collecting"  # still missing service and/or date
    OFFERING = "offering"  # options offered, waiting for the caller to pick
    AWAITING_CONFIRMATION = "awaiting_confirmation"  # read-back delivered, waiting for an explicit yes
    BOOKED = "booked"


class Outcome(StrEnum):
    NONE = "none"
    BOOKED = "booked"
    CANCELLED = "cancelled"


class TurnSource(StrEnum):
    TYPED = "typed"
    SPEECH = "speech"  # browser speech recognition
    LIVEKIT = "livekit"  # transcribed by the LiveKit worker's STT
    SCRIPT = "script"  # evaluation / demo script


class Turn(BaseModel):
    turn_id: str
    role: str  # "user" | "agent"
    text: str
    t_ms: float
    source: str | None = None
    interrupted: bool = False
    spoken_chars: int | None = None  # how much of an agent turn was heard before barge-in
    readback_span: tuple[int, int] | None = None  # char offsets of the server-authored read-back
    processing_ms: float | None = None  # server time from receiving the user turn to reply ready
    superseded: bool = False  # user turn whose agent reply was cancelled by a newer user turn


class Readback(BaseModel):
    """The confirmation prompt the caller must hear in full before a verbal yes counts."""

    draft_version: int
    agent_turn_id: str
    delivered: bool = True  # set False if a barge-in cut the read-back short


class ToolCallRecord(BaseModel):
    call_id: str
    turn_id: str
    name: str
    args: dict[str, Any]
    ok: bool
    summary: str
    error_code: str | None = None
    duration_ms: float
    t_ms: float


class Usage(BaseModel):
    llm_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    estimated_cost_usd: float = 0.0


class LatencyRecord(BaseModel):
    agent_turn_id: str | None
    source: str  # "server" | "browser_audio" | "livekit_metrics"
    metrics: dict[str, float]
    t_ms: float


class SessionState(BaseModel):
    session_id: str
    mode: TransportMode
    brain: BrainKind
    created_at: dt.datetime
    expires_at: dt.datetime
    status: str = "active"  # "active" | "ended"
    ended_reason: str | None = None
    phase: Phase = Phase.COLLECTING
    outcome: Outcome = Outcome.NONE
    draft: Draft = Field(default_factory=Draft)
    offers: list[SlotOption] = Field(default_factory=list)
    readback: Readback | None = None
    booking: Booking | None = None
    turns: list[Turn] = Field(default_factory=list)
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    latency: list[LatencyRecord] = Field(default_factory=list)
    usage: Usage = Field(default_factory=Usage)
    last_activity: dt.datetime | None = None
    microphone_consent: bool = False

    def user_turn_count(self) -> int:
        return sum(1 for t in self.turns if t.role == "user")

    def last_user_turn(self) -> Turn | None:
        return next((t for t in reversed(self.turns) if t.role == "user"), None)

    def turn(self, turn_id: str) -> Turn | None:
        return next((t for t in self.turns if t.turn_id == turn_id), None)
