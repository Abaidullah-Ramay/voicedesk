"""Server-side LiveKit access-token minting (the browser never sees the API key or secret).

Each VoiceDesk session gets its own room. The token's room configuration dispatches the VoiceDesk agent
worker with the session id in its metadata; because that metadata is inside the signed JWT, the caller
cannot point the worker at a different session.
"""

from __future__ import annotations

import datetime as dt
import json
from typing import Any

from voicedesk.config import Settings
from voicedesk.domain.errors import ProviderUnavailable


def room_name_for(session_id: str) -> str:
    return f"voicedesk-{session_id}"


def ensure_livekit_available(settings: Settings) -> None:
    """Raise a descriptive ``ProviderUnavailable`` unless LiveKit credentials and the extra are present."""
    if not settings.livekit_configured:
        raise ProviderUnavailable(
            "LiveKit is not configured: set LIVEKIT_URL, LIVEKIT_API_KEY and LIVEKIT_API_SECRET", provider="livekit"
        )
    try:
        import livekit.api  # noqa: F401
    except ImportError as exc:  # optional extra not installed
        raise ProviderUnavailable(
            "LiveKit support is not installed: run `uv sync --extra livekit`", provider="livekit"
        ) from exc


def mint_caller_token(settings: Settings, session_id: str) -> dict[str, Any]:
    """Return ``{url, room, token, expires_in}`` for the browser to join with ``livekit-client``."""
    ensure_livekit_available(settings)
    from livekit import api

    assert settings.livekit_api_key is not None and settings.livekit_api_secret is not None
    room = room_name_for(session_id)
    dispatch = api.RoomAgentDispatch(
        agent_name=settings.livekit_agent_name, metadata=json.dumps({"session_id": session_id})
    )
    token = (
        api.AccessToken(settings.livekit_api_key.get_secret_value(), settings.livekit_api_secret.get_secret_value())
        .with_identity(f"caller-{session_id[-8:]}")
        .with_name("Caller")
        .with_ttl(dt.timedelta(seconds=settings.livekit_token_ttl_seconds))
        # Least privilege: join this one room, publish the microphone, subscribe to the agent. No data channel.
        .with_grants(
            api.VideoGrants(
                room_join=True,
                room=room,
                can_publish=True,
                can_subscribe=True,
                can_publish_data=False,
                can_publish_sources=["microphone"],
            )
        )
        .with_room_config(api.RoomConfiguration(agents=[dispatch]))
        .to_jwt()
    )
    return {
        "url": settings.livekit_url,
        "room": room,
        "token": token,
        "expires_in": settings.livekit_token_ttl_seconds,
    }
