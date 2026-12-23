from typing import Any

from tests.conftest import new_state, tool_ctx
from voicedesk.container import Container
from voicedesk.orchestration.policy import ConfirmationSource
from voicedesk.orchestration.state import Outcome, Phase


def _check(container: Container, ctx: Any, service: str, date: str, pref: str = "any") -> Any:
    return container.tools.call(
        ctx, "check_availability", {"service_id": service, "date": date, "time_preference": pref}
    )


def test_exact_match_records_request_and_offers_it(container: Container) -> None:
    state = new_state(container)
    ctx = tool_ctx(state)
    result = _check(container, ctx, "svc-compressor", "2027-01-12", "08:00")
    assert result.ok and result.data["exact_match"]
    assert state.offers[0].start == "08:00" and state.offers[0].technician_id == "tech-ken"
    assert state.draft.service_id == "svc-compressor" and state.draft.version == 1
    assert state.phase == Phase.OFFERING


def test_unavailable_day_returns_nearest_distinct_alternatives(container: Container) -> None:
    state = new_state(container)
    result = _check(container, tool_ctx(state), "svc-forklift", "2027-01-06", "morning")
    assert result.ok and not result.data["available_on_requested_date"]
    starts = [(o.date.isoformat(), o.start) for o in state.offers]
    assert len(starts) == 3 and len(set(starts)) == 3  # three distinct real choices
    assert all(d > "2027-01-06" for d, _ in starts)


def test_invalid_inputs_are_refused_not_raised(container: Container) -> None:
    ctx = tool_ctx(new_state(container))
    assert _check(container, ctx, "svc-forklift", "2027-03-03").error_code == "invalid_date"
    assert _check(container, ctx, "svc-forklift", "next tuesday").error_code == "invalid_date"
    assert _check(container, ctx, "svc-forklift", "2027-01-12", "25:99").error_code == "invalid_time"
    assert _check(container, ctx, "svc-nope", "2027-01-12").error_code == "not_found"
    assert container.tools.call(ctx, "rm_rf", {}).error_code == "unknown_tool"
    assert container.tools.call(ctx, "select_slot", {"bogus": 1}).error_code == "bad_args"


def test_select_slot_only_accepts_offered_slots(container: Container) -> None:
    state = new_state(container)
    ctx = tool_ctx(state)
    # A real, open slot that was never offered (a model could hallucinate this id) is refused.
    result = container.tools.call(ctx, "select_slot", {"slot_id": "slot-20270112-0800-ken"})
    assert result.error_code == "not_offered"


def test_full_flow_commit_and_post_booking_guard(container: Container) -> None:
    state = new_state(container)
    events: list[tuple[str, dict[str, Any]]] = []
    ctx = tool_ctx(state, events)
    _check(container, ctx, "svc-compressor", "2027-01-12", "08:00")
    assert container.tools.call(ctx, "select_slot", {"slot_id": state.offers[0].slot_id}).ok
    assert container.tools.call(ctx, "request_confirmation", {}).ok and ctx.readback_requested
    # The UI path commits a specific version; a stale version is refused.
    assert not container.tools.commit(ctx, ConfirmationSource.UI, expected_version=1).ok
    result = container.tools.commit(ctx, ConfirmationSource.UI, expected_version=state.draft.version)
    assert result.ok and state.phase == Phase.BOOKED and state.outcome == Outcome.BOOKED
    replay = container.tools.commit(ctx, ConfirmationSource.UI, expected_version=state.draft.version)
    assert replay.ok and replay.data["duplicate"]
    assert len(container.store.bookings(state.session_id)) == 1
    blocked = _check(container, ctx, "svc-hvac", "2027-01-13")
    assert blocked.error_code == "already_booked"
    assert [t for t, _ in events].count("booking.committed") == 1


def test_request_confirmation_requires_complete_draft(container: Container) -> None:
    ctx = tool_ctx(new_state(container))
    assert container.tools.call(ctx, "request_confirmation", {}).error_code == "draft_incomplete"
    assert container.tools.call(ctx, "confirm_booking", {}).error_code == "draft_incomplete"


def test_cancel_clears_draft(container: Container) -> None:
    state = new_state(container)
    ctx = tool_ctx(state)
    _check(container, ctx, "svc-hvac", "2027-01-12")
    assert container.tools.call(ctx, "cancel_request", {}).ok
    assert state.draft.service_id is None and state.offers == [] and state.outcome == Outcome.CANCELLED


def test_slot_taken_between_selection_and_commit(container: Container) -> None:
    state = new_state(container)
    ctx = tool_ctx(state)
    _check(container, ctx, "svc-compressor", "2027-01-12", "08:00")
    container.tools.call(ctx, "select_slot", {"slot_id": state.offers[0].slot_id})
    slot_id = state.draft.slot.slot_id  # type: ignore[union-attr]
    container.store.commit_booking(
        slot_id=slot_id, service_id="svc-compressor", session_id="someone-else", draft_version=1, idempotency_key="x"
    )
    result = container.tools.commit(ctx, ConfirmationSource.UI, expected_version=state.draft.version)
    assert result.error_code == "slot_unavailable"
    assert state.draft.slot is None and state.phase == Phase.COLLECTING
