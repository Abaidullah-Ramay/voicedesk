"""SQLite persistence for the catalog, committed bookings and the session event log.

Concurrency model: every operation opens its own short-lived connection (WAL mode, busy timeout), so the
store is safe to share across threads and processes. Double-booking is prevented by two layers:

1. ``commit_booking`` runs inside ``BEGIN IMMEDIATE`` (one writer at a time) and re-checks the slot.
2. ``bookings.slot_id`` is UNIQUE, so even a buggy caller that skipped the check cannot insert a second row.

Duplicate confirmations are idempotent through ``bookings.idempotency_key`` (UNIQUE).
"""

from __future__ import annotations

import datetime as dt
import json
import secrets
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from voicedesk.domain.errors import NotFound, SlotUnavailable
from voicedesk.domain.models import Booking, Service, Slot, SlotOption, SlotStatus, Technician

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS services (
    service_id TEXT PRIMARY KEY, name TEXT NOT NULL, skill TEXT NOT NULL, description TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS technicians (
    technician_id TEXT PRIMARY KEY, name TEXT NOT NULL, skills TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS slots (
    slot_id TEXT PRIMARY KEY,
    technician_id TEXT NOT NULL REFERENCES technicians(technician_id),
    date TEXT NOT NULL,
    start TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('open', 'external')),
    UNIQUE (technician_id, date, start)
);
CREATE INDEX IF NOT EXISTS idx_slots_date ON slots(date);
CREATE TABLE IF NOT EXISTS bookings (
    booking_id TEXT PRIMARY KEY,
    confirmation_code TEXT NOT NULL UNIQUE,
    slot_id TEXT NOT NULL UNIQUE REFERENCES slots(slot_id),
    service_id TEXT NOT NULL REFERENCES services(service_id),
    session_id TEXT NOT NULL,
    draft_version INTEGER NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    type TEXT NOT NULL,
    t_ms REAL NOT NULL,
    wall_time TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_session ON events(session_id, seq);
CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL,
    ended_reason TEXT,
    snapshot TEXT NOT NULL
);
"""


class BookingStore:
    """Repository over one SQLite file."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        # isolation_level=None -> we issue BEGIN/COMMIT explicitly where atomicity matters.
        conn = sqlite3.connect(self.db_path, timeout=10.0, isolation_level=None, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 10000")
        try:
            yield conn
        finally:
            conn.close()

    # ------------------------------------------------------------------ setup
    def initialize(self, catalog: dict[str, Any], catalog_sha256: str) -> None:
        """(Re)create the database from a catalog document. Drops previous bookings and events."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        if self.db_path.exists():
            self.db_path.unlink()
        for suffix in ("-wal", "-shm"):
            side = self.db_path.with_name(self.db_path.name + suffix)
            if side.exists():
                side.unlink()
        with self.connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(SCHEMA)
            conn.execute("BEGIN")
            conn.executemany(
                "INSERT INTO services VALUES (:service_id, :name, :skill, :description)", catalog["services"]
            )
            conn.executemany(
                "INSERT INTO technicians VALUES (?, ?, ?)",
                [(t["technician_id"], t["name"], json.dumps(t["skills"])) for t in catalog["technicians"]],
            )
            conn.executemany(
                "INSERT INTO slots VALUES (:slot_id, :technician_id, :date, :start, :status)", catalog["slots"]
            )
            meta = {
                "dataset_version": catalog["dataset_version"],
                "catalog_sha256": catalog_sha256,
                "reference_date": catalog["reference_date"],
                "timezone": catalog["timezone"],
            }
            conn.executemany("INSERT INTO meta VALUES (?, ?)", list(meta.items()))
            conn.execute("COMMIT")

    def meta(self) -> dict[str, str]:
        if not self.db_path.exists():
            raise NotFound("database not seeded; run `voicedesk seed`", path=str(self.db_path))
        with self.connect() as conn:
            return {row["key"]: row["value"] for row in conn.execute("SELECT key, value FROM meta")}

    # ---------------------------------------------------------------- catalog
    def services(self) -> list[Service]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM services ORDER BY service_id").fetchall()
        return [Service(**dict(row)) for row in rows]

    def technicians(self) -> list[Technician]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM technicians ORDER BY technician_id").fetchall()
        return [
            Technician(technician_id=r["technician_id"], name=r["name"], skills=tuple(json.loads(r["skills"])))
            for r in rows
        ]

    def service(self, service_id: str) -> Service:
        for svc in self.services():
            if svc.service_id == service_id:
                return svc
        raise NotFound(f"unknown service '{service_id}'", service_id=service_id)

    def slot(self, slot_id: str) -> Slot:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM slots WHERE slot_id = ?", (slot_id,)).fetchone()
        if row is None:
            raise NotFound(f"unknown slot '{slot_id}'", slot_id=slot_id)
        return Slot(
            slot_id=row["slot_id"],
            technician_id=row["technician_id"],
            date=dt.date.fromisoformat(row["date"]),
            start=row["start"],
            status=SlotStatus(row["status"]),
        )

    def open_options(
        self, service_id: str, start_date: dt.date, end_date: dt.date, windows: tuple[str, ...]
    ) -> list[SlotOption]:
        """Open, unbooked slots for qualified technicians in [start_date, end_date], chronological.

        Read-only and advisory: the result can go stale immediately; commit re-validates.
        """
        service = self.service(service_id)
        placeholders = ",".join("?" for _ in windows)
        query = f"""
            SELECT s.slot_id, s.technician_id, t.name AS technician_name, t.skills, s.date, s.start
            FROM slots s JOIN technicians t ON t.technician_id = s.technician_id
            LEFT JOIN bookings b ON b.slot_id = s.slot_id
            WHERE s.status = 'open' AND b.booking_id IS NULL
              AND s.date BETWEEN ? AND ? AND s.start IN ({placeholders})
            ORDER BY s.date, s.start, s.technician_id
        """  # noqa: S608 - placeholders are generated '?' markers, values are bound parameters
        with self.connect() as conn:
            rows = conn.execute(query, (start_date.isoformat(), end_date.isoformat(), *windows)).fetchall()
        return [
            SlotOption(
                slot_id=r["slot_id"],
                service_id=service_id,
                technician_id=r["technician_id"],
                technician_name=r["technician_name"],
                date=dt.date.fromisoformat(r["date"]),
                start=r["start"],
            )
            for r in rows
            if service.skill in json.loads(r["skills"])
        ]

    def is_slot_bookable(self, slot_id: str, service_id: str) -> bool:
        with self.connect() as conn:
            return _slot_bookable(conn, slot_id, service_id)

    # --------------------------------------------------------------- bookings
    def commit_booking(
        self, *, slot_id: str, service_id: str, session_id: str, draft_version: int, idempotency_key: str
    ) -> tuple[Booking, bool]:
        """Atomically record a booking. Returns ``(booking, created)``; ``created`` is False for a replay.

        Raises ``SlotUnavailable`` if the slot is external, already booked, or the technician is unqualified.
        """
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing = conn.execute(
                    "SELECT booking_id FROM bookings WHERE idempotency_key = ?", (idempotency_key,)
                ).fetchone()
                if existing is not None:
                    conn.execute("COMMIT")
                    return self._booking(existing["booking_id"]), False
                if not _slot_bookable(conn, slot_id, service_id):
                    raise SlotUnavailable("that slot is no longer available", slot_id=slot_id)
                booking_id = "bk_" + secrets.token_hex(8)
                code = "VD-" + secrets.token_hex(3).upper()
                conn.execute(
                    "INSERT INTO bookings VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        booking_id,
                        code,
                        slot_id,
                        service_id,
                        session_id,
                        draft_version,
                        idempotency_key,
                        dt.datetime.now(dt.UTC).isoformat(),
                    ),
                )
                conn.execute("COMMIT")
            except sqlite3.IntegrityError as exc:
                # UNIQUE(slot_id) is the last line of defence against a concurrent writer.
                conn.execute("ROLLBACK")
                raise SlotUnavailable("that slot was just taken", slot_id=slot_id) from exc
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        return self._booking(booking_id), True

    def _booking(self, booking_id: str) -> Booking:
        with self.connect() as conn:
            row = conn.execute(
                """SELECT b.*, s.technician_id, s.date, s.start FROM bookings b
                   JOIN slots s ON s.slot_id = b.slot_id WHERE b.booking_id = ?""",
                (booking_id,),
            ).fetchone()
        if row is None:
            raise NotFound(f"unknown booking '{booking_id}'")
        return Booking(
            booking_id=row["booking_id"],
            confirmation_code=row["confirmation_code"],
            slot_id=row["slot_id"],
            service_id=row["service_id"],
            technician_id=row["technician_id"],
            date=dt.date.fromisoformat(row["date"]),
            start=row["start"],
            session_id=row["session_id"],
            draft_version=row["draft_version"],
            created_at=dt.datetime.fromisoformat(row["created_at"]),
        )

    def bookings(self, session_id: str | None = None) -> list[Booking]:
        with self.connect() as conn:
            if session_id is None:
                rows = conn.execute("SELECT booking_id FROM bookings ORDER BY created_at").fetchall()
            else:
                rows = conn.execute(
                    "SELECT booking_id FROM bookings WHERE session_id = ? ORDER BY created_at", (session_id,)
                ).fetchall()
        return [self._booking(r["booking_id"]) for r in rows]

    # ----------------------------------------------------------------- events
    def append_event(self, session_id: str, type_: str, t_ms: float, payload: dict[str, Any]) -> int:
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO events (session_id, type, t_ms, wall_time, payload) VALUES (?, ?, ?, ?, ?)",
                (session_id, type_, t_ms, dt.datetime.now(dt.UTC).isoformat(), json.dumps(payload, default=str)),
            )
            return int(cur.lastrowid or 0)

    def events(self, session_id: str, after_seq: int = 0, limit: int = 500) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM events WHERE session_id = ? AND seq > ? ORDER BY seq LIMIT ?",
                (session_id, after_seq, limit),
            ).fetchall()
        return [
            {
                "seq": r["seq"],
                "type": r["type"],
                "t_ms": r["t_ms"],
                "wall_time": r["wall_time"],
                "payload": json.loads(r["payload"]),
            }
            for r in rows
        ]

    # --------------------------------------------------------------- sessions
    def save_session(self, session_id: str, created_at: str, status: str, reason: str | None, snapshot: str) -> None:
        with self.connect() as conn:
            conn.execute(
                """INSERT INTO sessions VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(session_id) DO UPDATE SET status = excluded.status,
                   ended_reason = excluded.ended_reason, snapshot = excluded.snapshot""",
                (session_id, created_at, status, reason, snapshot),
            )

    def load_session_snapshot(self, session_id: str) -> str | None:
        with self.connect() as conn:
            row = conn.execute("SELECT snapshot FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
        return None if row is None else str(row["snapshot"])

    def mark_orphaned_sessions(self) -> int:
        """Sessions left 'active' by a previous process cannot resume (state lived in memory): end them."""
        with self.connect() as conn:
            cur = conn.execute(
                "UPDATE sessions SET status = 'ended', ended_reason = 'server_restart' WHERE status = 'active'"
            )
            return cur.rowcount


def _slot_bookable(conn: sqlite3.Connection, slot_id: str, service_id: str) -> bool:
    row = conn.execute(
        """SELECT s.status, t.skills, sv.skill, b.booking_id
           FROM slots s JOIN technicians t ON t.technician_id = s.technician_id
           JOIN services sv ON sv.service_id = ?
           LEFT JOIN bookings b ON b.slot_id = s.slot_id
           WHERE s.slot_id = ?""",
        (service_id, slot_id),
    ).fetchone()
    if row is None:
        return False
    return row["status"] == "open" and row["booking_id"] is None and row["skill"] in json.loads(row["skills"])
