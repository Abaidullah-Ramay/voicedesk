import datetime as dt
import threading

import pytest

from voicedesk.adapters.store import BookingStore
from voicedesk.config import Settings
from voicedesk.container import Container
from voicedesk.domain.errors import SlotUnavailable


def test_concurrent_commits_cannot_double_book(container: Container) -> None:
    store = container.store
    slot = store.open_options("svc-hvac", dt.date(2027, 1, 12), dt.date(2027, 1, 12), ("10:00",))[0]
    n = 16
    barrier = threading.Barrier(n)
    results: list[str] = []
    guard = threading.Lock()

    def attempt(i: int) -> None:
        # Separate BookingStore objects -> separate connections, like separate processes would have.
        own = BookingStore(store.db_path)
        barrier.wait()
        try:
            own.commit_booking(
                slot_id=slot.slot_id,
                service_id="svc-hvac",
                session_id=f"s{i}",
                draft_version=1,
                idempotency_key=f"k{i}",
            )
            outcome = "ok"
        except SlotUnavailable:
            outcome = "taken"
        with guard:
            results.append(outcome)

    threads = [threading.Thread(target=attempt, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count("ok") == 1 and results.count("taken") == n - 1
    assert len([b for b in store.bookings() if b.slot_id == slot.slot_id]) == 1


def test_idempotency_key_replays_return_original(container: Container) -> None:
    store = container.store
    slot = store.open_options("svc-hvac", dt.date(2027, 1, 12), dt.date(2027, 1, 12), ("10:00",))[0]
    first, created = store.commit_booking(
        slot_id=slot.slot_id, service_id="svc-hvac", session_id="s", draft_version=1, idempotency_key="same"
    )
    again, created_again = store.commit_booking(
        slot_id=slot.slot_id, service_id="svc-hvac", session_id="s", draft_version=1, idempotency_key="same"
    )
    assert created and not created_again and first.booking_id == again.booking_id
    assert slot.slot_id not in {o.slot_id for o in store.open_options("svc-hvac", slot.date, slot.date, ("10:00",))}


def test_external_and_unqualified_slots_are_refused(container: Container) -> None:
    store = container.store
    with pytest.raises(SlotUnavailable):  # Rosa is fully pre-booked on Jan 6
        store.commit_booking(
            slot_id="slot-20270106-0800-rosa",
            service_id="svc-forklift",
            session_id="s",
            draft_version=1,
            idempotency_key="a",
        )
    ken_open = store.open_options("svc-hvac", dt.date(2027, 1, 12), dt.date(2027, 1, 12), ("08:00",))
    ken_slot = next(o for o in ken_open if o.technician_id == "tech-ken")
    with pytest.raises(SlotUnavailable):  # Ken does not service forklifts
        store.commit_booking(
            slot_id=ken_slot.slot_id, service_id="svc-forklift", session_id="s", draft_version=1, idempotency_key="b"
        )


def test_orphaned_sessions_are_ended_on_restart(settings: Settings, container: Container) -> None:
    from tests.conftest import new_state
    from voicedesk.container import build_container

    state = new_state(container)
    rebuilt = build_container(settings)  # simulates a process restart over the same DB
    restored = rebuilt.sessions.get(state.session_id)
    assert restored.status == "ended" and restored.ended_reason == "server_restart"
