"""LiveKit integration contracts: token scope, worker->API bridge and metrics mapping (no LiveKit server)."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from tests.conftest import make_settings
from voicedesk.domain.errors import ProviderUnavailable

pytest.importorskip("livekit.api", reason="optional 'livekit' extra not installed")

from voicedesk.voice.livekit_token import mint_caller_token
from voicedesk.voice.livekit_worker import ApiBridge, metrics_payload

SID = "vs_" + "ab" * 16


def _claims(jwt: str) -> dict[str, Any]:
    payload = jwt.split(".")[1]
    return dict(json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))))


def test_token_is_scoped_to_one_room_and_dispatches_the_session(tmp_path: Path) -> None:
    settings = make_settings(
        tmp_path, LIVEKIT_URL="wss://example.invalid", LIVEKIT_API_KEY="key", LIVEKIT_API_SECRET="x" * 32
    )
    join = mint_caller_token(settings, SID)
    claims = _claims(join["token"])
    video = claims["video"]
    assert video["room"] == f"voicedesk-{SID}" and video["roomJoin"] is True
    assert video.get("canPublishData") is False and video.get("canPublishSources") == ["microphone"]
    assert claims["exp"] - claims["nbf"] <= settings.livekit_token_ttl_seconds
    dispatch = claims["roomConfig"]["agents"][0]
    assert dispatch["agentName"] == "voicedesk-agent" and json.loads(dispatch["metadata"]) == {"session_id": SID}


def test_token_requires_configuration(tmp_path: Path) -> None:
    with pytest.raises(ProviderUnavailable):
        mint_caller_token(make_settings(tmp_path), SID)


def test_bridge_posts_turns_and_handles_barge_in() -> None:
    seen: list[tuple[str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        seen.append((request.url.path, body))
        if request.url.path.endswith("/turns"):
            if body["text"] == "stale":
                return httpx.Response(409, json={"error": {"code": "superseded", "message": "", "details": {}}})
            return httpx.Response(200, json={"agent_turn": {"turn_id": "a_12345678", "text": "Which day?"}})
        return httpx.Response(200, json={})

    async def run() -> None:
        client = httpx.AsyncClient(base_url="http://api", transport=httpx.MockTransport(handler))
        bridge = ApiBridge("http://api", SID, client=client)
        reply = await bridge.turn("forklift please")
        assert reply is not None and reply.turn_id == "a_12345678"
        assert await bridge.turn("stale") is None
        await bridge.interrupted("a_12345678")
        await bridge.latency(None, {"tts_ttfb_ms": 120.0})
        await bridge.aclose()

    asyncio.run(run())
    assert seen[0] == (f"/voice/sessions/{SID}/turns", {"text": "forklift please", "source": "livekit"})
    assert seen[2] == (f"/voice/sessions/{SID}/interrupt", {"agent_turn_id": "a_12345678", "spoken_chars": 0})
    assert seen[3][1]["source"] == "livekit_metrics"


def test_bridge_rejects_forged_session_ids() -> None:
    with pytest.raises(ValueError, match="invalid"):
        ApiBridge("http://api", "../admin")


def test_metrics_mapping() -> None:
    eou = SimpleNamespace(
        type="eou_metrics", end_of_utterance_delay=0.5, transcription_delay=0.2, on_user_turn_completed_delay=0.3
    )
    assert metrics_payload(eou) == {
        "end_of_utterance_delay_ms": 500.0,
        "transcription_delay_ms": 200.0,
        "on_user_turn_completed_ms": 300.0,
    }
    assert metrics_payload(SimpleNamespace(type="tts_metrics", ttfb=0.25, cancelled=False)) == {"tts_ttfb_ms": 250.0}
    assert metrics_payload(SimpleNamespace(type="tts_metrics", ttfb=0.25, cancelled=True)) is None
    assert metrics_payload(SimpleNamespace(type="vad_metrics")) is None


def test_worker_server_builds_with_installed_livekit(tmp_path: Path) -> None:
    from voicedesk.voice.livekit_worker import build_server

    server = build_server(make_settings(tmp_path))
    assert type(server).__name__ == "AgentServer"


def test_worker_command_refuses_without_livekit_config(monkeypatch, capsys) -> None:
    from voicedesk import cli
    from voicedesk.config import get_settings

    for name in ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET"):
        monkeypatch.setenv(name, "")
    get_settings.cache_clear()
    try:
        assert cli.main(["worker", "start"]) == 2
    finally:
        get_settings.cache_clear()
    assert "LIVEKIT_URL" in capsys.readouterr().err
