"""Clean-start smoke: launch the real CLI server process on a free loopback port and run the demo over HTTP."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from voicedesk.config import PROJECT_ROOT

pytestmark = pytest.mark.e2e


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def server(tmp_path: Path) -> Iterator[str]:
    port = _free_port()
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith(("ANTHROPIC_", "LIVEKIT_", "VOICEDESK_"))},
        "VOICEDESK_RUNTIME_DIR": str(tmp_path),  # empty dir: proves the API seeds itself on clean start
        "VOICEDESK_API_PORT": str(port),
    }
    proc = subprocess.Popen(
        [sys.executable, "-m", "voicedesk.cli", "api"],
        cwd=PROJECT_ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                if httpx.get(f"{base}/readyz", timeout=0.5).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.1)
        else:
            proc.kill()
            raise RuntimeError(proc.stdout.read().decode() if proc.stdout else "server did not start")
        yield base
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def test_demo_script_over_http(server: str) -> None:
    with httpx.Client(base_url=server, timeout=10) as http:
        sid = http.post("/voice/sessions", json={"mode": "transcript"}).json()["session"]["session_id"]
        replies = []
        for text in [
            "Hi, I need a forklift safety inspection on Wednesday morning.",
            "Actually, can we do Thursday instead? Around ten.",
            "Yes, book it.",
        ]:
            resp = http.post(f"/voice/sessions/{sid}/turns", json={"text": text})
            assert resp.status_code == 200, resp.text
            replies.append(resp.json())
        assert "nothing open on Wednesday" in replies[0]["agent_turn"]["text"]
        assert replies[1]["view"]["verbal_confirmation_ready"]
        booking = replies[2]["view"]["session"]["booking"]
        assert booking["date"] == "2027-01-07" and booking["start"] == "10:00"
        http.post(f"/voice/sessions/{sid}/end", json={})
        with http.stream("GET", f"/voice/sessions/{sid}/events") as stream:
            types = [json.loads(line[5:])["type"] for line in stream.iter_lines() if line.startswith("data:")]
        assert types.count("booking.committed") == 1 and types[-1] == "session.ended"
