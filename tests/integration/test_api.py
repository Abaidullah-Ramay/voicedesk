"""HTTP contract: routes, error envelope, SSE, probes, and that no secrets leak."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from tests.conftest import make_settings
from voicedesk.api.app import create_app
from voicedesk.container import build_container


def _create(client: TestClient, **body: object) -> str:
    resp = client.post("/voice/sessions", json=body or {})
    assert resp.status_code == 201, resp.text
    return str(resp.json()["session"]["session_id"])


def test_probes_and_config(client: TestClient) -> None:
    assert client.get("/healthz").json() == {"status": "ok"}
    ready = client.get("/readyz")
    assert ready.status_code == 200 and ready.json()["dataset_version"] == "voicedesk-catalog-v1"
    config = client.get("/config").json()
    assert config["brains"] == ["fixture"] and config["livekit_configured"] is False
    assert config["default_brain"] == "fixture"
    catalog = client.get("/catalog").json()
    assert catalog["fictional"] is True and len(catalog["services"]) == 5


def test_booking_over_http(client: TestClient) -> None:
    sid = _create(client)
    turn = client.post(f"/voice/sessions/{sid}/turns", json={"text": "Compressor maintenance on January 12 at 8 am"})
    assert turn.status_code == 200
    view = turn.json()["view"]
    assert view["verbal_confirmation_ready"] and view["ui_confirmation_ready"]
    version = view["session"]["draft"]["version"]
    stale = client.post(f"/voice/sessions/{sid}/confirm", json={"draft_version": version + 5})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "confirmation_rejected"
    ok = client.post(f"/voice/sessions/{sid}/confirm", json={"draft_version": version})
    assert ok.status_code == 200 and ok.json()["view"]["session"]["booking"]["start"] == "08:00"
    ended = client.post(f"/voice/sessions/{sid}/end", json={"reason": "user_ended"})
    assert ended.json()["session"]["status"] == "ended"
    after = client.post(f"/voice/sessions/{sid}/turns", json={"text": "hello"})
    assert after.status_code == 409 and after.json()["error"]["code"] == "session_ended"


def test_interrupt_and_latency_endpoints(client: TestClient) -> None:
    sid = _create(client, mode="browser_voice", microphone_consent=True)
    turn = client.post(
        f"/voice/sessions/{sid}/turns", json={"text": "Generator load test on January 8 at 1 pm", "source": "speech"}
    )
    agent = turn.json()["agent_turn"]
    resp = client.post(f"/voice/sessions/{sid}/interrupt", json={"agent_turn_id": agent["turn_id"], "spoken_chars": 4})
    assert resp.status_code == 200 and resp.json()["verbal_confirmation_ready"] is False
    lat = client.post(
        f"/voice/sessions/{sid}/latency",
        json={
            "agent_turn_id": agent["turn_id"],
            "source": "browser_audio",
            "metrics": {"end_of_turn_to_first_audio_ms": 812.5},
        },
    )
    assert lat.status_code == 204
    session = client.get(f"/voice/sessions/{sid}").json()["session"]
    assert any(r["source"] == "browser_audio" for r in session["latency"])


def test_error_envelope_for_bad_input(client: TestClient) -> None:
    unknown = client.get("/voice/sessions/vs_" + "0" * 32)
    assert unknown.status_code == 404 and unknown.json()["error"]["code"] == "not_found"
    malformed = client.get("/voice/sessions/../../etc/passwd")
    assert malformed.status_code in {404, 422} and "error" in malformed.json()
    bad_id = client.get("/voice/sessions/not-a-session")
    assert bad_id.status_code == 422 and bad_id.json()["error"]["code"] == "invalid_input"
    sid = _create(client)
    too_long = client.post(f"/voice/sessions/{sid}/turns", json={"text": "x" * 4001})
    assert too_long.status_code == 422
    extra = client.post(f"/voice/sessions/{sid}/turns", json={"text": "hi", "role": "system"})
    assert extra.status_code == 422  # unknown fields are rejected, not ignored
    no_consent = client.post("/voice/sessions", json={"mode": "browser_voice"})
    assert no_consent.status_code == 422 and no_consent.json()["error"]["code"] == "invalid_input"
    livekit = client.post("/voice/sessions", json={"mode": "livekit", "microphone_consent": True})
    assert livekit.status_code == 503 and livekit.json()["error"]["code"] == "provider_unavailable"
    claude = client.post("/voice/sessions", json={"brain": "claude"})
    assert claude.status_code == 503
    assert client.get("/nope").json()["error"]["code"] == "not_found"


def test_sse_stream_replays_events_and_closes_after_end(client: TestClient) -> None:
    sid = _create(client)
    client.post(f"/voice/sessions/{sid}/turns", json={"text": "forklift inspection tomorrow"})
    client.post(f"/voice/sessions/{sid}/end", json={})
    types = []
    with client.stream("GET", f"/voice/sessions/{sid}/events") as stream:
        assert stream.headers["content-type"].startswith("text/event-stream")
        for line in stream.iter_lines():
            if line.startswith("data:"):
                types.append(json.loads(line[5:])["type"])
    assert types[0] == "session.created" and types[-1] == "session.ended"
    assert "user.turn" in types and "agent.reply" in types
    history = client.get(f"/voice/sessions/{sid}/events.json", params={"after": 2}).json()["events"]
    assert all(e["seq"] > 2 for e in history)


def test_livekit_session_returns_a_scoped_token(tmp_path: Path) -> None:
    settings = make_settings(
        tmp_path, LIVEKIT_URL="ws://127.0.0.1:7880", LIVEKIT_API_KEY="devkey", LIVEKIT_API_SECRET="s" * 32
    )
    with TestClient(create_app(build_container(settings))) as client:
        resp = client.post("/voice/sessions", json={"mode": "livekit", "microphone_consent": True})
        assert resp.status_code == 201
        body = resp.json()
        assert body["livekit"]["room"] == "voicedesk-" + body["session"]["session_id"]
        assert "devkey" not in json.dumps(body["session"]) and ("s" * 32) not in resp.text
        sid = body["session"]["session_id"]
        assert client.get(f"/voice/sessions/{sid}").json()["livekit"] is None  # token is returned only once


def test_config_never_exposes_secrets(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, ANTHROPIC_API_KEY="sk-ant-test-not-real")
    with TestClient(create_app(build_container(settings))) as client:
        text = client.get("/config").text
        assert "sk-ant" not in text and "claude" in client.get("/config").json()["brains"]
