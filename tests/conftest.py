"""Shared fixtures. Every test gets its own runtime dir and freshly seeded SQLite DB; no network, no keys."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from voicedesk.api.app import create_app
from voicedesk.config import PROJECT_ROOT, Settings
from voicedesk.container import Container, build_container
from voicedesk.orchestration.state import SessionState, TransportMode
from voicedesk.orchestration.tools import TurnToolContext

REFERENCE_DATE = dt.date(2027, 1, 4)


def make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    # _env_file=None and explicit None credentials: tests must never pick up a developer's real keys.
    base: dict[str, Any] = {
        "runtime_dir": tmp_path,
        "data_dir": PROJECT_ROOT / "data",
        "ANTHROPIC_API_KEY": None,
        "LIVEKIT_URL": None,
        "LIVEKIT_API_KEY": None,
        "LIVEKIT_API_SECRET": None,
    }
    base.update(overrides)
    return Settings(_env_file=None, **base)  # type: ignore[call-arg]


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path)


@pytest.fixture
def container(settings: Settings) -> Container:
    return build_container(settings)


@pytest.fixture
def client(container: Container) -> Iterator[TestClient]:
    with TestClient(create_app(container)) as test_client:
        yield test_client


def new_state(container: Container) -> SessionState:
    from voicedesk.config import BrainKind

    return container.sessions.create(TransportMode.TRANSCRIPT, BrainKind.FIXTURE, False)


def tool_ctx(state: SessionState, events: list[tuple[str, dict[str, Any]]] | None = None) -> TurnToolContext:
    sink = events if events is not None else []
    return TurnToolContext(
        state=state, turn_id="a_00000000", clock_ms=lambda: 0.0, emit=lambda t, p: sink.append((t, p))
    )
