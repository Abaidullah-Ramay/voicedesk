"""Deterministic fixture brain: rule-based NLU + a small dialogue policy + templated replies.

SIMULATED. This stands in for a language model so the whole product (tools, policy gate, transactional
commit, interruptions, UI, evaluation) runs with no credentials and no network. Its results say nothing
about real model quality. It uses exactly the same ``BookingTools`` as the Claude brain.
"""

from __future__ import annotations

import datetime as dt

from voicedesk.domain.models import SlotOption, format_date, format_time
from voicedesk.orchestration.brain import BrainReply
from voicedesk.orchestration.nlu import Parsed, parse
from voicedesk.orchestration.policy import ConfirmationIntent, classify_confirmation
from voicedesk.orchestration.state import Phase
from voicedesk.orchestration.tools import BookingTools, ToolResult, TurnToolContext


class FixtureBrain:
    name = "fixture"

    def __init__(self, reference_date: dt.date, technician_names: dict[str, str], service_names: dict[str, str]):
        self.today = reference_date
        self.technician_names = technician_names
        self.service_names = service_names

    def forget(self, session_id: str) -> None:  # stateless: everything lives in SessionState
        return None

    async def respond(self, ctx: TurnToolContext, user_text: str, tools: BookingTools) -> BrainReply:
        return BrainReply(text=self._decide(ctx, user_text, tools))

    # ------------------------------------------------------------------ policy
    def _decide(self, ctx: TurnToolContext, user_text: str, tools: BookingTools) -> str:
        state = ctx.state
        p = parse(user_text, self.today, self.technician_names)

        if state.phase == Phase.BOOKED and state.booking is not None:
            code = state.booking.confirmation_code
            if "bye" in p.intents:
                return f"Thanks for calling. Your confirmation code is {code}. Goodbye!"
            if classify_confirmation(user_text) == ConfirmationIntent.AFFIRM:
                tools.call(ctx, "confirm_booking", {})  # replay -> idempotent, no second booking
                return f"You're all set. That appointment is already booked under code {code}."
            return f"Your appointment is booked under code {code}. For any other changes, please start a new call."

        if "cancel" in p.intents:
            tools.call(ctx, "cancel_request", {})
            return "No problem, I've cancelled that request and nothing was booked. Is there anything else?"
        if "bye" in p.intents and not p.has_request_info:
            return "Okay. Nothing has been booked. Goodbye!"

        if state.phase == Phase.AWAITING_CONFIRMATION and not p.has_request_info and p.option_index is None:
            return self._handle_confirmation_reply(ctx, user_text, tools)

        if p.ambiguous_service:
            return "I heard more than one service. Which one should I book: " + self._service_list() + "?"

        draft = state.draft
        if state.offers and p.date is not None and all(o.date != p.date for o in state.offers):
            # "Monday" right after options were offered on a later Monday refers to the offered Monday.
            same_weekday = [o.date for o in state.offers if o.date.weekday() == p.date.weekday()]
            if same_weekday:
                p.date = same_weekday[0]
        if state.offers and p.service_id in (None, draft.service_id):
            picked = self._pick_offer(state.offers, p)
            if picked is not None:
                return self._select_and_read_back(ctx, tools, picked, prefix="Great.")

        service_id = p.service_id or draft.service_id
        if service_id is None:
            if p.date or p.time_pref:
                tools.call(ctx, "record_request", _request_args(None, p.date, p))
            if "ask_services" in p.intents or "greeting" in p.intents:
                return "Hi! I can book " + self._service_list() + ". Which service do you need?"
            return "Which service do you need? I can book " + self._service_list() + "."

        if p.ambiguous_date:
            tools.call(ctx, "record_request", _request_args(service_id, None, p))
            return "Which day works best for you? For example, Tuesday or January 12."
        day = p.date or draft.date
        if day is None:
            tools.call(ctx, "record_request", _request_args(service_id, None, p))
            name = self.service_names[service_id]
            return f"Sure, a {name[0].lower() + name[1:]}. What day would you like?"

        pref = p.time_pref or draft.time_pref
        pref_arg = "any" if pref is None else (pref.time if pref.kind == "exact" and pref.time else pref.kind)
        result = tools.call(
            ctx, "check_availability", {"service_id": service_id, "date": day.isoformat(), "time_preference": pref_arg}
        )
        if not result.ok:
            if result.error_code == "invalid_date":
                tools.call(ctx, "record_request", {"service_id": service_id, "date": None, "time_preference": None})
                last = tools.last_date
                return (
                    f"I can only book between {format_date(self.today)} and {format_date(last)}. "
                    "Which day would you like?"
                )
            return "Sorry, I couldn't check that. Could you say the day and time again?"
        lead = "Sure, let me update that. " if "correction" in p.intents else ""
        return lead + self._describe_availability(ctx, tools, result, day)

    def _handle_confirmation_reply(self, ctx: TurnToolContext, user_text: str, tools: BookingTools) -> str:
        intent = classify_confirmation(user_text)
        if intent == ConfirmationIntent.AFFIRM:
            result = tools.call(ctx, "confirm_booking", {})
            if result.ok:
                code = result.data["confirmation_code"]
                return f"Done! Your appointment is booked. Your confirmation code is {code}."
            if result.error_code in {"readback_interrupted", "readback_outdated", "no_readback"}:
                tools.call(ctx, "request_confirmation", {})
                return "Before I book it, let me repeat the details."
            if result.error_code == "slot_unavailable":
                return "Sorry, that slot was just taken by someone else. Which other day or time would work?"
            return "Sorry, I couldn't complete that booking. Could we go over the details again?"
        if intent == ConfirmationIntent.DENY:
            ctx.state.phase = Phase.OFFERING if ctx.state.offers else Phase.COLLECTING
            return "Okay, I haven't booked anything. What would you like to change: the day, the time, or the service?"
        tools.call(ctx, "request_confirmation", {})
        return "Sorry, I need a clear yes or no."

    def _describe_availability(
        self, ctx: TurnToolContext, tools: BookingTools, result: ToolResult, day: dt.date
    ) -> str:
        data = result.data
        offers = ctx.state.offers
        if data["exact_match"] and offers:
            return self._select_and_read_back(ctx, tools, offers[0], prefix="Good news, that time is open.")
        if data["available_on_requested_date"] and offers:
            pref = ctx.state.draft.time_pref
            missed = ""
            if pref is not None and pref.kind == "exact" and pref.time:
                missed = f"{format_time(pref.time)} isn't available. "
            return f"{missed}On {format_date(day)} I have {_spoken_list(offers, same_day=True)}. Which works for you?"
        if offers:
            pref = ctx.state.draft.time_pref
            label = f" {pref.label()}" if pref is not None and pref.kind != "any" else ""
            return (
                f"Sorry, there's nothing open on {format_date(day)}{label}. The nearest openings are "
                f"{_spoken_list(offers, same_day=False)}. Would one of those work?"
            )
        return "I don't see any openings within two weeks of that date. Would you like to try a different day?"

    def _select_and_read_back(self, ctx: TurnToolContext, tools: BookingTools, option: SlotOption, prefix: str) -> str:
        selected = tools.call(ctx, "select_slot", {"slot_id": option.slot_id})
        if not selected.ok:
            return "Sorry, that slot was just taken. Would another time work?"
        tools.call(ctx, "request_confirmation", {})
        return prefix

    def _pick_offer(self, offers: list[SlotOption], p: Parsed) -> SlotOption | None:
        if p.option_index is not None:
            index = p.option_index if p.option_index >= 0 else len(offers) - 1
            return offers[index] if 0 <= index < len(offers) else None
        if not (p.technician_hint or p.time_pref or p.date):
            return None
        candidates = offers
        if p.technician_hint:
            candidates = [o for o in candidates if o.technician_id == p.technician_hint]
        if p.date:
            candidates = [o for o in candidates if o.date == p.date]
        if p.time_pref is not None and p.time_pref.kind == "exact":
            candidates = [o for o in candidates if o.start == p.time_pref.time]
        elif p.time_pref is not None and p.time_pref.kind in {"morning", "afternoon"}:
            candidates = [o for o in candidates if o.start in p.time_pref.windows()]
        if not (p.technician_hint or p.time_pref) and len(candidates) > 1:
            return None  # only a day was named and several options fall on it: re-offer that day instead
        return candidates[0] if candidates else None

    def _service_list(self) -> str:
        names = [n[0].lower() + n[1:] for n in self.service_names.values()]
        return ", ".join(names[:-1]) + ", or " + names[-1]


def _request_args(service_id: str | None, day: dt.date | None, p: Parsed) -> dict[str, str | None]:
    pref = p.time_pref
    return {
        "service_id": service_id,
        "date": day.isoformat() if day else None,
        "time_preference": None if pref is None else (pref.time if pref.kind == "exact" else pref.kind),
    }


def _spoken_list(offers: list[SlotOption], *, same_day: bool) -> str:
    parts = [f"{format_time(o.start)} with {o.technician_name}" if same_day else o.spoken() for o in offers]
    if len(parts) == 1:
        return parts[0]
    return ", ".join(parts[:-1]) + ", or " + parts[-1]
