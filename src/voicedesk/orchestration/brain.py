"""The ``DialogueBrain`` protocol shared by the deterministic fixture policy and the live Claude adapter."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from voicedesk.orchestration.tools import BookingTools, TurnToolContext


@dataclass
class BrainReply:
    text: str
    model: str | None = None  # provider model id for live brains; None for the fixture policy
    input_tokens: int = 0
    output_tokens: int = 0
    llm_calls: int = 0
    error_code: str | None = None  # set when the brain degraded to a safe fallback reply


class DialogueBrain(Protocol):
    """Decides the agent's reply for one user turn, acting only through ``BookingTools``."""

    name: str

    async def respond(self, ctx: TurnToolContext, user_text: str, tools: BookingTools) -> BrainReply: ...

    def forget(self, session_id: str) -> None:
        """Release any per-session memory (called when a session ends)."""
        ...
