"""Scheduled monitoring.

In-app scheduler: jobs run while the application is open (including minimised to the tray).
It is NOT a Windows service - when the app is closed, nothing runs, and the UI says so.
On next launch, overdue jobs are reported and run once (no burst of missed runs).
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

from ..db.database import Database

INTERVALS = {
    "Every 1 hour": 60, "Every 3 hours": 180, "Every 6 hours": 360, "Every 12 hours": 720,
    "Daily": 1440, "Weekly": 10080,
}
MIN_CUSTOM_MINUTES = 30  # protects Blinkit from over-frequent polling


def _fmt(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat(sep=" ")


def save_schedule(db: Database, project_id: int, label: str, minutes: Optional[int] = None, enabled: bool = True,
                  start: Optional[datetime] = None) -> int:
    mins = INTERVALS.get(label, minutes)
    if not mins or mins < MIN_CUSTOM_MINUTES:
        raise ValueError(f"Interval must be at least {MIN_CUSTOM_MINUTES} minutes")
    nxt = _fmt(start or (datetime.now() + timedelta(minutes=mins)))
    return db.exec("INSERT INTO schedules(project_id, interval_minutes, label, enabled, next_run) VALUES(?,?,?,?,?) "
                   "ON CONFLICT(project_id) DO UPDATE SET interval_minutes=excluded.interval_minutes, label=excluded.label, "
                   "enabled=excluded.enabled, next_run=excluded.next_run",
                   (project_id, mins, label if label in INTERVALS else f"Every {mins} minutes", int(enabled), nxt))


def set_enabled(db: Database, project_id: int, enabled: bool):
    db.exec("UPDATE schedules SET enabled=? WHERE project_id=?", (int(enabled), project_id))


def due_jobs(db: Database, now: Optional[datetime] = None) -> list:
    n = _fmt(now or datetime.now())
    return db.q("SELECT * FROM schedules WHERE enabled=1 AND next_run<=? ORDER BY next_run", (n,))


def mark_ran(db: Database, schedule_id: int, session_id: Optional[int], now: Optional[datetime] = None):
    now = now or datetime.now()
    row = db.one("SELECT interval_minutes FROM schedules WHERE id=?", (schedule_id,))
    nxt = now + timedelta(minutes=row["interval_minutes"])
    db.exec("UPDATE schedules SET last_run=?, next_run=?, last_session_id=? WHERE id=?",
            (_fmt(now), _fmt(nxt), session_id, schedule_id))
