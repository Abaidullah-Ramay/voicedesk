"""Explicit domain errors. Each carries a stable machine-readable ``code`` used by the API error envelope."""

from __future__ import annotations

from typing import Any


class VoiceDeskError(Exception):
    """Base class. ``status`` is the HTTP status the API maps it to."""

    code = "voicedesk_error"
    status = 400

    def __init__(self, message: str, **details: Any) -> None:
        super().__init__(message)
        self.message = message
        self.details = details


class NotFound(VoiceDeskError):
    code = "not_found"
    status = 404


class InvalidInput(VoiceDeskError):
    code = "invalid_input"
    status = 422


class SessionEnded(VoiceDeskError):
    code = "session_ended"
    status = 409


class LimitExceeded(VoiceDeskError):
    code = "limit_exceeded"
    status = 429


class SlotUnavailable(VoiceDeskError):
    """The slot was taken (or never open) when we re-checked it inside the commit transaction."""

    code = "slot_unavailable"
    status = 409


class ConfirmationRejected(VoiceDeskError):
    """The confirmation policy refused to commit (stale version, no read-back, not affirmative...)."""

    code = "confirmation_rejected"
    status = 409


class ProviderUnavailable(VoiceDeskError):
    """A live provider is not configured, timed out or failed."""

    code = "provider_unavailable"
    status = 503


class BudgetExceeded(VoiceDeskError):
    code = "budget_exceeded"
    status = 429
