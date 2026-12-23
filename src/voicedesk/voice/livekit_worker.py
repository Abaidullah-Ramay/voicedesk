"""LiveKit Agents worker: real streaming audio transport for VoiceDesk.

Pipeline: caller mic (WebRTC) -> LiveKit room -> STT (configurable, e.g. ``deepgram/nova-3``) -> LiveKit turn
handling (endpointing, interruptions) -> **VoiceDesk API** ``POST /voice/sessions/{id}/turns`` (fixture or
Claude brain + booking tools + confirmation gate) -> ``session.say(reply)`` -> TTS (e.g. ``cartesia/sonic-3``)
-> caller speaker.

No LLM is configured inside LiveKit. ``on_user_turn_completed`` sends the transcript to the API and raises
``StopResponse`` so LiveKit does not try to generate its own reply (verified against livekit-agents 1.9.7:
the hook runs before the session's "no LLM" check). Booking tools therefore stay server-side only.

Interruptions: LiveKit interrupts agent speech when the caller talks over it; a done-callback reports the
interruption to the API with ``spoken_chars=0`` (conservative: an interrupted read-back is invalidated).

Run (requires `uv sync --extra livekit`, a LiveKit server/project and STT/TTS access):
    uv run voicedesk worker dev
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Coroutine
from dataclasses import dataclass
from typing import Any

import httpx

from voicedesk.config import Settings, get_settings

log = logging.getLogger("voicedesk.worker")
SESSION_ID_RE = re.compile(r"^vs_[0-9a-f]{32}$")
GREETING = "Hi, this is VoiceDesk. Which equipment service would you like to book?"


@dataclass
class AgentTurn:
    turn_id: str
    text: str


class ApiBridge:
    """Thin, bounded HTTP client from the worker to the VoiceDesk API for one session."""

    def __init__(self, base_url: str, session_id: str, client: httpx.AsyncClient | None = None) -> None:
        if not SESSION_ID_RE.match(session_id):
            raise ValueError("invalid VoiceDesk session id in dispatch metadata")
        self.session_id = session_id
        self._client = client or httpx.AsyncClient(base_url=base_url, timeout=httpx.Timeout(25.0, connect=3.0))
        self._background: set[asyncio.Task[None]] = set()

    def fire(self, coro: Coroutine[Any, Any, None]) -> None:
        """Run a best-effort report without blocking the audio path; keep a reference and log failures."""
        task = asyncio.ensure_future(coro)
        self._background.add(task)

        def _done(t: asyncio.Task[None]) -> None:
            self._background.discard(t)
            if not t.cancelled() and t.exception() is not None:
                log.warning("VoiceDesk API report failed: %s", t.exception())

        task.add_done_callback(_done)

    async def turn(self, text: str) -> AgentTurn | None:
        """Send a final transcript. Returns None if a newer utterance superseded this one (barge-in)."""
        resp = await self._client.post(
            f"/voice/sessions/{self.session_id}/turns", json={"text": text, "source": "livekit"}
        )
        if resp.status_code == 409 and resp.json().get("error", {}).get("code") == "superseded":
            return None
        resp.raise_for_status()
        agent = resp.json()["agent_turn"]
        return AgentTurn(turn_id=agent["turn_id"], text=agent["text"])

    async def interrupted(self, agent_turn_id: str, spoken_chars: int = 0) -> None:
        await self._client.post(
            f"/voice/sessions/{self.session_id}/interrupt",
            json={"agent_turn_id": agent_turn_id, "spoken_chars": spoken_chars},
        )

    async def latency(self, agent_turn_id: str | None, metrics: dict[str, float]) -> None:
        await self._client.post(
            f"/voice/sessions/{self.session_id}/latency",
            json={"agent_turn_id": agent_turn_id, "source": "livekit_metrics", "metrics": metrics},
        )

    async def end(self, reason: str) -> None:
        await self._client.post(f"/voice/sessions/{self.session_id}/end", json={"reason": reason})

    async def aclose(self) -> None:
        await self._client.aclose()


def metrics_payload(metric: Any) -> dict[str, float] | None:
    """Map LiveKit metrics objects to the latency fields VoiceDesk displays (seconds -> ms)."""
    kind = getattr(metric, "type", None)
    if kind == "eou_metrics":
        return {
            "end_of_utterance_delay_ms": float(metric.end_of_utterance_delay) * 1000,
            "transcription_delay_ms": float(metric.transcription_delay) * 1000,
            "on_user_turn_completed_ms": float(metric.on_user_turn_completed_delay) * 1000,
        }
    if kind == "tts_metrics" and not getattr(metric, "cancelled", False):
        return {"tts_ttfb_ms": float(metric.ttfb) * 1000}
    return None


def build_server(settings: Settings | None = None) -> Any:
    """Construct the ``AgentServer``. Imports LiveKit lazily so the core package works without the extra."""
    from livekit.agents import Agent, AgentServer, AgentSession, JobContext, StopResponse, llm

    settings = settings or get_settings()
    server = AgentServer()

    class VoiceDeskAgent(Agent):
        def __init__(self, bridge: ApiBridge) -> None:
            super().__init__(instructions="Dialogue is handled by the VoiceDesk API; this agent only relays.")
            self.bridge = bridge

        async def on_user_turn_completed(self, turn_ctx: llm.ChatContext, new_message: llm.ChatMessage) -> None:
            text = (new_message.text_content or "").strip()
            if text:
                reply = await self.bridge.turn(text)
                if reply is not None:
                    handle = self.session.say(reply.text)

                    def _on_done(h: Any, turn_id: str = reply.turn_id) -> None:
                        if h.interrupted:
                            self.bridge.fire(self.bridge.interrupted(turn_id, 0))

                    handle.add_done_callback(_on_done)
            raise StopResponse()

    @server.rtc_session(agent_name=settings.livekit_agent_name)
    async def entrypoint(ctx: JobContext) -> None:
        session_id = json.loads(ctx.job.metadata or "{}").get("session_id", "")
        bridge = ApiBridge(settings.worker_api_base_url, session_id)
        session: AgentSession[Any] = AgentSession(
            stt=settings.livekit_stt,
            tts=settings.livekit_tts,
            turn_handling={"interruption": {"enabled": True}, "endpointing": {"min_delay": 0.4, "max_delay": 2.5}},
        )

        @session.on("metrics_collected")
        def _metrics(event: Any) -> None:
            payload = metrics_payload(event.metrics)
            if payload:
                # LiveKit speech ids are not VoiceDesk turn ids, so the record is session-level.
                bridge.fire(bridge.latency(None, payload))

        @session.on("close")
        def _closed(event: Any) -> None:
            bridge.fire(bridge.end("livekit_closed"))

        ctx.add_shutdown_callback(bridge.aclose)
        await session.start(room=ctx.room, agent=VoiceDeskAgent(bridge))
        session.say(GREETING)

    return server


def run(argv: list[str], settings: Settings | None = None) -> None:
    """Delegate to the LiveKit CLI (``dev``, ``start``, ``console``...)."""
    import os
    import sys

    from livekit.agents import cli

    # The LiveKit SDK reads credentials from the process environment only; values that came from .env
    # via our settings are exported here so both sides use the same configuration.
    settings = settings or get_settings()
    exported = {
        "LIVEKIT_URL": settings.livekit_url,
        "LIVEKIT_API_KEY": settings.livekit_api_key.get_secret_value() if settings.livekit_api_key else None,
        "LIVEKIT_API_SECRET": settings.livekit_api_secret.get_secret_value() if settings.livekit_api_secret else None,
    }
    for name, value in exported.items():
        if value:
            os.environ.setdefault(name, value)
    sys.argv = ["voicedesk-worker", *argv]
    cli.run_app(build_server(settings))
