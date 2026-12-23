"""Settings boundary: placeholders copied from .env.example must not enable live integrations."""

from __future__ import annotations

from pathlib import Path

from voicedesk.config import Settings

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_env_example_parses_and_keeps_live_integrations_off() -> None:
    settings = Settings(_env_file=PROJECT_ROOT / ".env.example")  # type: ignore[call-arg]
    assert settings.api_host == "127.0.0.1"
    assert settings.api_port == 8108
    assert settings.anthropic_api_key is None
    assert settings.livekit_url is None
    assert not settings.livekit_configured


def test_blank_credentials_are_unset(monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "   ")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "")
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.anthropic_api_key is None
    assert settings.livekit_api_secret is None


def test_real_credential_is_kept_secret(monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-real")
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.anthropic_api_key is not None
    assert "sk-test-not-real" not in repr(settings)
