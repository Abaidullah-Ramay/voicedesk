"""Booking domain types: catalog entities, the per-session booking draft and committed bookings.

These are plain Pydantic models with no I/O, shared by the store, the tools, the brains and the API.
"""

from __future__ import annotations

import datetime as dt
import re
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator

# The only bookable start times. A slot is one technician x one window on one weekday.
APPOINTMENT_WINDOWS: tuple[str, ...] = ("08:00", "10:00", "13:00", "15:00")
WINDOW_MINUTES = 120
MORNING_WINDOWS = ("08:00", "10:00")
AFTERNOON_WINDOWS = ("13:00", "15:00")

_HHMM = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")


class Service(BaseModel):
    model_config = ConfigDict(frozen=True)

    service_id: str
    name: str
    skill: str
    description: str


class Technician(BaseModel):
    model_config = ConfigDict(frozen=True)

    technician_id: str
    name: str
    skills: tuple[str, ...]


class SlotStatus(StrEnum):
    OPEN = "open"
    EXTERNAL = "external"  # pre-booked by another (fictional) customer in the seed calendar


class Slot(BaseModel):
    model_config = ConfigDict(frozen=True)

    slot_id: str
    technician_id: str
    date: dt.date
    start: str  # HH:MM local time
    status: SlotStatus


class TimePreference(BaseModel):
    """What the caller asked for: a window of the day or an exact clock time."""

    model_config = ConfigDict(frozen=True)

    kind: str = Field(pattern="^(any|morning|afternoon|exact)$")
    time: str | None = None  # HH:MM when kind == "exact"

    @field_validator("time")
    @classmethod
    def _valid_time(cls, value: str | None) -> str | None:
        if value is not None and not _HHMM.match(value):
            raise ValueError("time must be HH:MM")
        return value

    def label(self) -> str:
        if self.kind == "exact" and self.time:
            return f"at {format_time(self.time)}"
        return {"any": "any time", "morning": "in the morning", "afternoon": "in the afternoon"}.get(
            self.kind, self.kind
        )

    def windows(self) -> tuple[str, ...]:
        if self.kind == "morning":
            return MORNING_WINDOWS
        if self.kind == "afternoon":
            return AFTERNOON_WINDOWS
        return APPOINTMENT_WINDOWS


class SlotOption(BaseModel):
    """A concrete, currently-open slot offered to the caller."""

    model_config = ConfigDict(frozen=True)

    slot_id: str
    service_id: str
    technician_id: str
    technician_name: str
    date: dt.date
    start: str

    def spoken(self) -> str:
        return f"{format_date(self.date)} at {format_time(self.start)} with {self.technician_name}"


class Draft(BaseModel):
    """The booking being assembled in a session. ``version`` increments on every material change.

    Invariant: a draft never holds or reserves a slot; availability is re-validated at commit time.
    """

    service_id: str | None = None
    date: dt.date | None = None
    time_pref: TimePreference | None = None
    slot: SlotOption | None = None
    version: int = 0

    @property
    def complete(self) -> bool:
        return self.service_id is not None and self.slot is not None

    def missing_fields(self) -> list[str]:
        missing = []
        if self.service_id is None:
            missing.append("service")
        if self.date is None and self.slot is None:
            missing.append("date")
        return missing


class Booking(BaseModel):
    """A committed (simulated) appointment."""

    booking_id: str
    confirmation_code: str
    slot_id: str
    service_id: str
    technician_id: str
    date: dt.date
    start: str
    session_id: str
    draft_version: int
    created_at: dt.datetime


def format_time(hhmm: str) -> str:
    """'13:00' -> '1:00 PM' (speech-friendly)."""
    hour, minute = (int(part) for part in hhmm.split(":"))
    suffix = "AM" if hour < 12 else "PM"
    hour12 = hour % 12 or 12
    return f"{hour12}:{minute:02d} {suffix}"


def format_date(day: dt.date) -> str:
    """2027-01-06 -> 'Wednesday, January 6'."""
    return f"{day.strftime('%A')}, {day.strftime('%B')} {day.day}"
