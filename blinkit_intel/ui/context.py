"""Application context shared by all pages + thread bridges (business logic stays outside the UI)."""
from __future__ import annotations

import logging
import traceback
from typing import Any, Callable, Optional

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

from ..config import Settings, save_settings
from ..db.database import Database
from ..engine.controller import ExtractionController
from ..location.resolver import LocationResolver

log = logging.getLogger("bip")


class Bus(QObject):
    """Cross-thread event bus. Controller callbacks arrive on the worker thread; emitting a
    signal hands them to the GUI thread via a queued connection."""
    engine_event = Signal(dict)
    project_changed = Signal(int)
    data_changed = Signal()
    notify = Signal(str, str)  # title, message


class _Job(QRunnable):
    class S(QObject):
        done = Signal(object)
        error = Signal(str)

    def __init__(self, fn, *a, **kw):
        super().__init__()
        self.fn, self.a, self.kw = fn, a, kw
        self.s = _Job.S()

    def run(self):
        try:
            self.s.done.emit(self.fn(*self.a, **self.kw))
        except Exception as e:
            log.error("background job failed: %s", traceback.format_exc())
            self.s.error.emit(f"{type(e).__name__}: {e}")


_jobs: set = set()


def run_bg(fn: Callable, *a, on_done: Optional[Callable[[Any], None]] = None,
           on_error: Optional[Callable[[str], None]] = None, **kw):
    j = _Job(fn, *a, **kw)
    _jobs.add(j)
    j.setAutoDelete(False)

    def fin(*_):
        _jobs.discard(j)
    if on_done:
        j.s.done.connect(on_done)
    if on_error:
        j.s.error.connect(on_error)
    j.s.done.connect(fin)
    j.s.error.connect(fin)
    QThreadPool.globalInstance().start(j)


class AppContext:
    def __init__(self, db: Database, settings: Settings):
        self.db = db
        self.settings = settings
        self.bus = Bus()
        self.resolver = LocationResolver(db, use_api=settings.postal_api_enabled)
        self.controller = ExtractionController(db, settings, self.resolver, on_event=self.bus.engine_event.emit)
        pid = settings.current_project_id
        self.project_id = pid if pid and db.project(pid) else db.ensure_default_project()
        self.last_sync: Optional[str] = None

    @property
    def project(self):
        return self.db.project(self.project_id)

    def set_project(self, pid: int):
        self.project_id = pid
        self.settings.current_project_id = pid
        save_settings(self.settings)
        self.bus.project_changed.emit(pid)

    def save_settings(self):
        save_settings(self.settings)
        self.resolver.use_api = self.settings.postal_api_enabled
        self.controller.settings = self.settings
