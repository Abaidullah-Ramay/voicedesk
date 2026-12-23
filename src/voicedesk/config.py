"""Runtime configuration, loaded from environment variables (prefix ``VOICEDESK_``) or a local ``.env``.

Fixture mode is the default and makes no network calls. Live integrations (Claude, LiveKit) are
enabled only when explicitly configured; missing credentials produce clear errors, never silent fallbacks.
"""

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class BrainKind(StrEnum):
    """Which dialogue brain decides the agent's next action."""

    FIXTURE = "fixture"  # deterministic rule-based policy; simulated, no network
    CLAUDE = "claude"  # Anthropic Messages API with tool use; live, costs money


class Settings(BaseSettings):
    """All tunables in one validated object. Values here are limits, not secrets, unless typed SecretStr."""

    model_config = SettingsConfigDict(env_prefix="VOICEDESK_", env_file=".env", extra="ignore")

    # --- serving ---
    api_host: str = "127.0.0.1"
    api_port: int = 8108
    cors_origins: list[str] = Field(default_factory=lambda: ["http://127.0.0.1:3108", "http://localhost:3108"])

    # --- data ---
    data_dir: Path = PROJECT_ROOT / "data"
    runtime_dir: Path = PROJECT_ROOT / ".runtime"
    db_filename: str = "voicedesk.sqlite3"

    # --- dialogue brain ---
    default_brain: BrainKind = BrainKind.FIXTURE

    # --- session limits (bounded execution) ---
    max_active_sessions: int = Field(20, ge=1, le=500)
    session_ttl_seconds: int = Field(15 * 60, ge=30)
    session_idle_seconds: int = Field(5 * 60, ge=10)
    max_turns_per_session: int = Field(40, ge=2, le=200)
    max_utterance_chars: int = Field(500, ge=20, le=4000)
    turn_timeout_seconds: float = Field(20.0, gt=0, le=120)
    cleanup_interval_seconds: float = Field(30.0, gt=0)

    # --- Claude (live brain) ---
    # Read from ANTHROPIC_API_KEY (shell or .env). Optional: without it the SDK's own credential chain
    # (e.g. an `ant auth login` profile) is used. Never logged or sent to the frontend.
    anthropic_api_key: SecretStr | None = Field(None, validation_alias="ANTHROPIC_API_KEY")
    claude_model: str = "claude-opus-5-5"
    claude_effort: str = "low"
    claude_max_tokens: int = Field(1024, ge=256, le=8192)
    claude_max_tool_rounds: int = Field(4, ge=1, le=8)
    claude_timeout_seconds: float = Field(15.0, gt=0, le=120)
    claude_max_retries: int = Field(1, ge=0, le=3)
    claude_session_token_budget: int = Field(120_000, ge=1_000)
    claude_server_fallbacks: bool = True
    # USD per million tokens, used only for the *estimated* cost display; override when pricing changes.
    claude_price_input_per_mtok: float = 4.0
    claude_price_output_per_mtok: float = 20.0

    # --- LiveKit (real streaming transport) ---
    # Standard LiveKit variable names (shared with the `livekit-agents` worker CLI).
    livekit_url: str | None = Field(None, validation_alias="LIVEKIT_URL")
    livekit_api_key: SecretStr | None = Field(None, validation_alias="LIVEKIT_API_KEY")
    livekit_api_secret: SecretStr | None = Field(None, validation_alias="LIVEKIT_API_SECRET")
    livekit_agent_name: str = "voicedesk-agent"
    livekit_token_ttl_seconds: int = Field(600, ge=60, le=3600)
    livekit_stt: str = "deepgram/nova-3"
    livekit_tts: str = "cartesia/sonic-3"
    # The worker reaches the API over HTTP; it never touches the booking DB directly.
    worker_api_base_url: str = "http://127.0.0.1:8108"

    @field_validator("anthropic_api_key", "livekit_url", "livekit_api_key", "livekit_api_secret", mode="before")
    @classmethod
    def _blank_is_unset(cls, value: Any) -> Any:
        """Treat ``KEY=`` (as copied from .env.example) as not configured rather than as an empty credential."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @property
    def db_path(self) -> Path:
        return self.runtime_dir / self.db_filename

    @property
    def fixtures_dir(self) -> Path:
        return self.data_dir / "fixtures"

    @property
    def livekit_configured(self) -> bool:
        return bool(self.livekit_url and self.livekit_api_key and self.livekit_api_secret)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
