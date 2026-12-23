"""Narrow booking tools. The only way either brain can read availability or change a session's booking state.

Each tool validates its inputs server-side, mutates only the session's draft (never the calendar), and
returns a ``ToolResult`` with a model-facing payload plus a short human summary for the tool-history panel.
The one exception is ``confirm_booking``, which commits through the confirmation gate and the store's
transactional ``commit_booking``.
"""

from __future__ import annotations

import datetime as dt
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from voicedesk.adapters.store import BookingStore
from voicedesk.domain.errors import InvalidInput, SlotUnavailable, VoiceDeskError
from voicedesk.domain.models import (
    APPOINTMENT_WINDOWS,
    Booking,
    SlotOption,
    TimePreference,
    format_date,
    format_time,
)
from voicedesk.orchestration.policy import ConfirmationSource, confirmation_gate
from voicedesk.orchestration.state import Outcome, Phase, Readback, SessionState, ToolCallRecord

MAX_OPTIONS = 3
ALTERNATIVE_SEARCH_DAYS = 14

EventSink = Callable[[str, dict[str, Any]], None]
_BLOCKED_AFTER_BOOKING = frozenset(
    {"record_request", "check_availability", "select_slot", "request_confirmation", "cancel_request"}
)


@dataclass
class ToolResult:
    ok: bool
    data: dict[str, Any]
    summary: str
    error_code: str | None = None


@dataclass
class TurnToolContext:
    """Everything tools need for one agent turn. ``readback_requested`` tells the engine to append the
    server-authored read-back to this turn's reply."""

    state: SessionState
    turn_id: str
    clock_ms: Callable[[], float]
    emit: EventSink
    readback_requested: bool = False
    committed: Booking | None = None
    calls: list[ToolCallRecord] = field(default_factory=list)


class BookingTools:
    """Tool implementations over a store and a fixed scenario calendar window."""

    def __init__(self, store: BookingStore, reference_date: dt.date, horizon_days: int) -> None:
        self.store = store
        self.reference_date = reference_date
        self.last_date = reference_date + dt.timedelta(days=horizon_days - 1)

    # ---------------------------------------------------------------- dispatch
    def call(self, ctx: TurnToolContext, name: str, args: dict[str, Any]) -> ToolResult:
        """Run one tool by name with untrusted arguments; record it in the session's tool history."""
        started = time.perf_counter()
        handler = self._handlers().get(name)
        if handler is None:
            result = ToolResult(False, {"error": f"unknown tool '{name}'"}, f"unknown tool {name}", "unknown_tool")
        elif ctx.state.phase == Phase.BOOKED and name in _BLOCKED_AFTER_BOOKING:
            # One booking per session: the committed appointment must not drift after confirmation.
            result = ToolResult(
                False, {"error": "this session already has a booking"}, f"{name}: already booked", "already_booked"
            )
        else:
            try:
                result = handler(ctx, **args)
            except TypeError:
                result = ToolResult(False, {"error": "invalid arguments"}, f"{name}: invalid arguments", "bad_args")
            except VoiceDeskError as exc:
                result = ToolResult(False, {"error": exc.message}, f"{name}: {exc.message}", exc.code)
        record = ToolCallRecord(
            call_id="tc_" + secrets.token_hex(4),
            turn_id=ctx.turn_id,
            name=name,
            args=_safe_args(args),
            ok=result.ok,
            summary=result.summary,
            error_code=result.error_code,
            duration_ms=round((time.perf_counter() - started) * 1000, 3),
            t_ms=ctx.clock_ms(),
        )
        ctx.state.tool_calls.append(record)
        ctx.calls.append(record)
        ctx.emit("agent.tool_call", record.model_dump())
        return result

    def _handlers(self) -> dict[str, Callable[..., ToolResult]]:
        return {
            "list_services": self.list_services,
            "record_request": self.record_request,
            "check_availability": self.check_availability,
            "select_slot": self.select_slot,
            "request_confirmation": self.request_confirmation,
            "confirm_booking": self.confirm_booking,
            "cancel_request": self.cancel_request,
        }

    # ------------------------------------------------------------------ tools
    def list_services(self, ctx: TurnToolContext) -> ToolResult:
        services = [{"service_id": s.service_id, "name": s.name} for s in self.store.services()]
        return ToolResult(True, {"services": services}, f"{len(services)} services")

    def record_request(
        self,
        ctx: TurnToolContext,
        service_id: str | None = None,
        date: str | None = None,
        time_preference: str | None = None,
    ) -> ToolResult:
        """Save whatever part of the request the caller has given so far (e.g. a service but no date yet)."""
        draft = ctx.state.draft
        service = self.store.service(service_id).service_id if service_id else draft.service_id
        day = self._parse_date(date) if date else draft.date
        pref = parse_time_preference(time_preference) if time_preference else draft.time_pref
        if (service, day, pref) != (draft.service_id, draft.date, draft.time_pref):
            draft.service_id, draft.date, draft.time_pref = service, day, pref
            draft.slot = None
            draft.version += 1
            ctx.state.readback = None
            ctx.state.offers = []
            ctx.state.phase = Phase.COLLECTING
            if ctx.state.outcome == Outcome.CANCELLED:
                ctx.state.outcome = Outcome.NONE
            ctx.emit("draft.updated", {"draft": draft.model_dump(mode="json"), "reason": "request_recorded"})
        return ToolResult(
            True,
            {"draft": draft.model_dump(mode="json", exclude={"slot"}), "missing": draft.missing_fields()},
            f"request: service={service or '?'} date={day.isoformat() if day else '?'}",
        )

    def check_availability(
        self, ctx: TurnToolContext, service_id: str, date: str, time_preference: str = "any"
    ) -> ToolResult:
        """Record the caller's request in the draft and return up to 3 open options.

        If nothing matches on the requested day, return the nearest alternatives (same part of day first).
        """
        service = self.store.service(service_id)
        day = self._parse_date(date)
        pref = parse_time_preference(time_preference)
        self._update_request(ctx, service_id=service.service_id, day=day, pref=pref)

        same_day = self.store.open_options(service.service_id, day, day, APPOINTMENT_WINDOWS)
        matching = _rank_for_preference(same_day, pref)
        exact = [o for o in matching if pref.kind == "exact" and o.start == pref.time]
        alternatives: list[SlotOption] = []
        if not matching:
            later = self.store.open_options(
                service.service_id,
                day + dt.timedelta(days=1),
                min(day + dt.timedelta(days=ALTERNATIVE_SEARCH_DAYS), self.last_date),
                APPOINTMENT_WINDOWS,
            )
            alternatives = _diversify(_rank_for_preference(later, pref, keep_all_days=True))
        offers = _diversify(exact or matching) if matching else alternatives
        ctx.state.offers = offers
        if ctx.state.phase != Phase.BOOKED:
            ctx.state.phase = Phase.OFFERING if offers else Phase.COLLECTING
        data = {
            "requested": {"service_id": service.service_id, "date": day.isoformat(), "time_preference": pref.label()},
            "exact_match": bool(exact),
            "available_on_requested_date": bool(matching),
            "options": [_option_payload(o, i) for i, o in enumerate(offers)],
        }
        if matching:
            summary = f"{service.name} on {day.isoformat()}: {len(matching)} open ({pref.label()})"
        else:
            summary = f"none on {day.isoformat()} {pref.label()}; {len(alternatives)} alternatives"
        return ToolResult(True, data, summary)

    def select_slot(self, ctx: TurnToolContext, slot_id: str) -> ToolResult:
        """Choose one of the options most recently offered. Unoffered or now-taken slots are refused."""
        option = next((o for o in ctx.state.offers if o.slot_id == slot_id), None)
        if option is None:
            return ToolResult(
                False, {"error": "slot was not among the offered options"}, "slot not offered", "not_offered"
            )
        if not self.store.is_slot_bookable(option.slot_id, option.service_id):
            ctx.state.offers = [o for o in ctx.state.offers if o.slot_id != slot_id]
            return ToolResult(False, {"error": "slot just became unavailable"}, "slot taken", "slot_unavailable")
        draft = ctx.state.draft
        if draft.slot is None or draft.slot.slot_id != option.slot_id:
            draft.slot = option
            draft.date = option.date
            draft.service_id = option.service_id
            draft.version += 1
            ctx.state.readback = None
            ctx.emit("draft.updated", {"draft": draft.model_dump(mode="json"), "reason": "slot_selected"})
        return ToolResult(
            True, {"selected": _option_payload(option, 0), "draft_version": draft.version}, option.spoken()
        )

    def request_confirmation(self, ctx: TurnToolContext) -> ToolResult:
        """Ask the engine to read back the complete draft. Required before a verbal confirmation counts."""
        draft = ctx.state.draft
        if not draft.complete or draft.slot is None:
            return ToolResult(
                False,
                {"error": "draft incomplete", "missing": draft.missing_fields() or ["slot"]},
                "cannot read back: draft incomplete",
                "draft_incomplete",
            )
        if not self.store.is_slot_bookable(draft.slot.slot_id, draft.slot.service_id):
            return ToolResult(
                False, {"error": "slot no longer available"}, "slot taken before read-back", "slot_unavailable"
            )
        ctx.readback_requested = True
        ctx.state.phase = Phase.AWAITING_CONFIRMATION
        return ToolResult(
            True,
            {"note": "The server will read the details back to the caller verbatim. Do not repeat them."},
            f"read-back of draft v{draft.version}",
        )

    def confirm_booking(self, ctx: TurnToolContext) -> ToolResult:
        """Commit the draft if (and only if) the confirmation gate allows a verbal confirmation."""
        return self.commit(ctx, ConfirmationSource.VERBAL)

    def commit(
        self, ctx: TurnToolContext, source: ConfirmationSource, expected_version: int | None = None
    ) -> ToolResult:
        state = ctx.state
        decision = confirmation_gate(state, source, expected_version=expected_version)
        if not decision.allowed:
            ctx.emit("booking.rejected", {"reason": decision.reason, "source": source.value})
            return ToolResult(
                False, {"error": decision.reason}, f"confirmation refused: {decision.reason}", decision.reason
            )
        draft = state.draft
        assert draft.slot is not None and draft.service_id is not None  # guaranteed by the gate
        key = f"{state.session_id}:{draft.slot.slot_id}:v{draft.version}"
        if state.booking is not None and state.phase == Phase.BOOKED:
            key = f"{state.session_id}:{state.booking.slot_id}:v{state.booking.draft_version}"
        try:
            booking, created = self.store.commit_booking(
                slot_id=draft.slot.slot_id,
                service_id=draft.service_id,
                session_id=state.session_id,
                draft_version=draft.version,
                idempotency_key=key,
            )
        except SlotUnavailable:
            state.offers = []
            state.readback = None
            state.phase = Phase.COLLECTING
            draft.slot = None
            draft.version += 1
            ctx.emit("booking.rejected", {"reason": "slot_unavailable", "source": source.value})
            return ToolResult(
                False, {"error": "slot was taken before commit"}, "slot taken at commit", "slot_unavailable"
            )
        state.booking = booking
        state.phase = Phase.BOOKED
        state.outcome = Outcome.BOOKED
        ctx.committed = booking
        if created:
            ctx.emit("booking.committed", {"booking": booking.model_dump(mode="json"), "source": source.value})
        else:
            ctx.emit("booking.duplicate_ignored", {"booking_id": booking.booking_id, "source": source.value})
        return ToolResult(
            True,
            {"confirmation_code": booking.confirmation_code, "duplicate": not created},
            f"{'booked' if created else 'already booked'} {booking.confirmation_code}",
        )

    def cancel_request(self, ctx: TurnToolContext) -> ToolResult:
        """Abandon the in-progress request. Committed bookings are out of scope for this demo."""
        state = ctx.state
        if state.phase == Phase.BOOKED:
            return ToolResult(
                False, {"error": "already booked"}, "cannot cancel a committed booking here", "already_booked"
            )
        state.draft.service_id = None
        state.draft.date = None
        state.draft.time_pref = None
        state.draft.slot = None
        state.draft.version += 1
        state.offers = []
        state.readback = None
        state.phase = Phase.COLLECTING
        state.outcome = Outcome.CANCELLED
        ctx.emit("draft.updated", {"draft": state.draft.model_dump(mode="json"), "reason": "cancelled"})
        return ToolResult(True, {"cancelled": True}, "request cancelled")

    # --------------------------------------------------------------- helpers
    def _parse_date(self, value: str) -> dt.date:
        try:
            day = dt.date.fromisoformat(value)
        except (TypeError, ValueError) as exc:
            raise BadDate("date must be YYYY-MM-DD", value=value) from exc
        if day < self.reference_date or day > self.last_date:
            raise BadDate(
                f"date must be between {self.reference_date.isoformat()} and {self.last_date.isoformat()}",
                value=value,
            )
        return day

    def _update_request(self, ctx: TurnToolContext, *, service_id: str, day: dt.date, pref: TimePreference) -> None:
        draft = ctx.state.draft
        changed = (draft.service_id, draft.date, draft.time_pref) != (service_id, day, pref)
        if not changed:
            return
        slot_still_fits = (
            draft.slot is not None
            and draft.slot.service_id == service_id
            and draft.slot.date == day
            and draft.slot.start in pref.windows()
            and (pref.kind != "exact" or draft.slot.start == pref.time)
        )
        draft.service_id, draft.date, draft.time_pref = service_id, day, pref
        if not slot_still_fits:
            draft.slot = None
            ctx.state.readback = None
        draft.version += 1
        if ctx.state.outcome == Outcome.CANCELLED:
            ctx.state.outcome = Outcome.NONE
        ctx.emit("draft.updated", {"draft": draft.model_dump(mode="json"), "reason": "request_changed"})

    def readback_text(self, state: SessionState) -> str:
        draft = state.draft
        assert draft.slot is not None and draft.service_id is not None
        service = self.store.service(draft.service_id)
        return (
            f"To confirm: {service.name}, {format_date(draft.slot.date)} at {format_time(draft.slot.start)} "
            f"with {draft.slot.technician_name}. Shall I book it?"
        )

    def mark_readback(self, state: SessionState, agent_turn_id: str) -> None:
        state.readback = Readback(draft_version=state.draft.version, agent_turn_id=agent_turn_id)


class BadDate(InvalidInput):
    code = "invalid_date"


def parse_time_preference(value: str) -> TimePreference:
    """Accept 'any' | 'morning' | 'afternoon' | 'HH:MM'."""
    value = (value or "any").strip().lower()
    if value in {"any", "morning", "afternoon"}:
        return TimePreference(kind=value)
    try:
        return TimePreference(kind="exact", time=value)
    except ValueError as exc:
        raise BadTime("time_preference must be any, morning, afternoon or HH:MM", value=value) from exc


class BadTime(InvalidInput):
    code = "invalid_time"


def _minutes(hhmm: str) -> int:
    hour, minute = hhmm.split(":")
    return int(hour) * 60 + int(minute)


def _rank_for_preference(
    options: list[SlotOption], pref: TimePreference, *, keep_all_days: bool = False
) -> list[SlotOption]:
    """Order options by how well they fit the preference.

    Same-day search: a window preference filters; an exact time sorts by distance (09:00 -> 08:00/10:00).
    Alternative-day search (``keep_all_days``): earliest day first, preferred part of day first within a day.
    """
    if pref.kind in {"morning", "afternoon"} and not keep_all_days:
        return [o for o in options if o.start in pref.windows()]
    if pref.kind == "exact" and pref.time:
        target = _minutes(pref.time)
        return sorted(options, key=lambda o: (o.date, abs(_minutes(o.start) - target), o.start, o.technician_id))
    if pref.kind in {"morning", "afternoon"}:
        return sorted(options, key=lambda o: (o.date, o.start not in pref.windows(), o.start, o.technician_id))
    return options


def _diversify(options: list[SlotOption], limit: int = MAX_OPTIONS) -> list[SlotOption]:
    """Prefer options at distinct (date, time) so three offers are three real choices, keeping rank order."""
    seen: set[tuple[dt.date, str]] = set()
    distinct: list[SlotOption] = []
    rest: list[SlotOption] = []
    for option in options:
        key = (option.date, option.start)
        (rest if key in seen else distinct).append(option)
        seen.add(key)
    return (distinct + rest)[:limit]


def _option_payload(option: SlotOption, index: int) -> dict[str, Any]:
    return {
        "option": index + 1,
        "slot_id": option.slot_id,
        "date": option.date.isoformat(),
        "start": option.start,
        "technician": option.technician_name,
        "spoken": option.spoken(),
    }


def _safe_args(args: dict[str, Any]) -> dict[str, Any]:
    """Tool args are typed IDs/dates only, but cap sizes so a hostile model cannot bloat the log."""
    return {
        str(k)[:40]: (str(v)[:80] if not isinstance(v, int | float | bool) else v) for k, v in list(args.items())[:8]
    }


# Anthropic tool definitions (JSON Schema). strict=True makes the API guarantee schema-valid inputs;
# the handlers above still validate every value server-side.
def tool_schemas(service_ids: list[str]) -> list[dict[str, Any]]:
    def obj(props: dict[str, Any], required: list[str]) -> dict[str, Any]:
        return {"type": "object", "properties": props, "required": required, "additionalProperties": False}

    return [
        {
            "name": "list_services",
            "description": "List the bookable equipment services with their ids.",
            "input_schema": obj({}, []),
            "strict": True,
        },
        {
            "name": "record_request",
            "description": (
                "Save the parts of the request the caller has given when you cannot check availability yet "
                "(for example a service without a date). Pass null for unknown fields."
            ),
            "input_schema": obj(
                {
                    "service_id": {"anyOf": [{"type": "string", "enum": service_ids}, {"type": "null"}]},
                    "date": {"anyOf": [{"type": "string", "description": "YYYY-MM-DD"}, {"type": "null"}]},
                    "time_preference": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                },
                ["service_id", "date", "time_preference"],
            ),
            "strict": True,
        },
        {
            "name": "check_availability",
            "description": (
                "Record what the caller wants and look up open appointment windows. Returns up to 3 options; "
                "if the requested day has none, returns the nearest alternatives. Call again whenever the caller "
                "changes the service, date or time."
            ),
            "input_schema": obj(
                {
                    "service_id": {"type": "string", "enum": service_ids},
                    "date": {"type": "string", "description": "YYYY-MM-DD"},
                    "time_preference": {
                        "type": "string",
                        "description": "'any', 'morning', 'afternoon', or an exact 24h time 'HH:MM'",
                    },
                },
                ["service_id", "date", "time_preference"],
            ),
            "strict": True,
        },
        {
            "name": "select_slot",
            "description": "Choose one of the options returned by the latest check_availability, by slot_id.",
            "input_schema": obj({"slot_id": {"type": "string"}}, ["slot_id"]),
            "strict": True,
        },
        {
            "name": "request_confirmation",
            "description": (
                "When a slot is selected, call this so the server reads the full booking details back to the "
                "caller. Do not restate the details yourself."
            ),
            "input_schema": obj({}, []),
            "strict": True,
        },
        {
            "name": "confirm_booking",
            "description": (
                "Commit the booking. Only call this when the caller has clearly said yes to the most recent "
                "read-back. The server independently verifies the confirmation and may refuse."
            ),
            "input_schema": obj({}, []),
            "strict": True,
        },
        {
            "name": "cancel_request",
            "description": "Abandon the current booking request when the caller asks to cancel or stop.",
            "input_schema": obj({}, []),
            "strict": True,
        },
    ]
