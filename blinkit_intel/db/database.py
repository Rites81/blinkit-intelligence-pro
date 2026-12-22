"""SQLite persistence layer.

* WAL mode + a process-wide lock so the UI thread and the extraction thread can share it.
* Product observations are append-only: every successful extraction adds rows, history
  is never overwritten. "Current" views select the latest observation.
* Tasks double as checkpoints: an interrupted session resumes from its pending tasks.
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Optional

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS projects(
    id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, description TEXT DEFAULT '',
    keywords_json TEXT DEFAULT '[]', pins_json TEXT DEFAULT '[]',
    negatives_json TEXT DEFAULT '{}', created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS keyword_lists(
    id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT NOT NULL, group_name TEXT DEFAULT '',
    keywords_json TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(project_id, name));
CREATE TABLE IF NOT EXISTS sessions(
    id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, started_at TEXT NOT NULL, finished_at TEXT,
    status TEXT NOT NULL, keywords_json TEXT NOT NULL, pins_json TEXT NOT NULL, trigger TEXT DEFAULT 'manual');
CREATE TABLE IF NOT EXISTS tasks(
    id INTEGER PRIMARY KEY, session_id INTEGER NOT NULL, pin TEXT NOT NULL, keyword TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER DEFAULT 0, serviceability TEXT,
    availability TEXT, tech_state TEXT, delivery_eta TEXT DEFAULT '', products_found INTEGER DEFAULT 0,
    matched INTEGER DEFAULT 0, error TEXT DEFAULT '', started_at TEXT, finished_at TEXT,
    UNIQUE(session_id, pin, keyword));
CREATE INDEX IF NOT EXISTS ix_tasks_session ON tasks(session_id, status);
CREATE TABLE IF NOT EXISTS products(
    id INTEGER PRIMARY KEY, session_id INTEGER NOT NULL, task_id INTEGER NOT NULL, project_id INTEGER NOT NULL,
    pin TEXT NOT NULL, keyword TEXT NOT NULL, product_key TEXT NOT NULL, name TEXT NOT NULL,
    brand TEXT DEFAULT '', category TEXT DEFAULT '', quantity TEXT DEFAULT '', mrp REAL, selling_price REAL,
    discount_pct REAL, in_stock INTEGER NOT NULL, delivery_eta TEXT DEFAULT '', product_id TEXT DEFAULT '',
    url TEXT DEFAULT '', image_url TEXT DEFAULT '', sponsored INTEGER DEFAULT 0, relevance REAL DEFAULT 0,
    is_match INTEGER DEFAULT 0, city TEXT DEFAULT '', area TEXT DEFAULT '', observed_at TEXT NOT NULL,
    UNIQUE(task_id, product_key));
CREATE INDEX IF NOT EXISTS ix_products_key ON products(project_id, product_key, pin, observed_at);
CREATE INDEX IF NOT EXISTS ix_products_session ON products(session_id);
CREATE TABLE IF NOT EXISTS match_decisions(
    id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, keyword TEXT NOT NULL, product_key TEXT NOT NULL,
    decision TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(project_id, keyword, product_key));
CREATE TABLE IF NOT EXISTS locations(
    pin TEXT PRIMARY KEY, city TEXT DEFAULT '', district TEXT DEFAULT '', state TEXT DEFAULT '',
    area TEXT DEFAULT '', localities_json TEXT DEFAULT '[]', postal_valid INTEGER, source TEXT DEFAULT '',
    updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS postal_directory(
    pin TEXT NOT NULL, office TEXT NOT NULL, office_type TEXT DEFAULT '', taluk TEXT DEFAULT '',
    district TEXT DEFAULT '', state TEXT DEFAULT '', city TEXT DEFAULT '');
CREATE INDEX IF NOT EXISTS ix_postal_pin ON postal_directory(pin);
CREATE INDEX IF NOT EXISTS ix_postal_city ON postal_directory(city);
CREATE INDEX IF NOT EXISTS ix_postal_district ON postal_directory(district);
CREATE TABLE IF NOT EXISTS serviceability_log(
    id INTEGER PRIMARY KEY, session_id INTEGER, pin TEXT NOT NULL, status TEXT NOT NULL,
    detail TEXT DEFAULT '', delivery_eta TEXT DEFAULT '', checked_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS errors(
    id INTEGER PRIMARY KEY, session_id INTEGER, task_id INTEGER, pin TEXT DEFAULT '', keyword TEXT DEFAULT '',
    kind TEXT NOT NULL, message TEXT NOT NULL, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS exec_log(
    id INTEGER PRIMARY KEY, session_id INTEGER, level TEXT NOT NULL, message TEXT NOT NULL, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS alert_rules(
    id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, kind TEXT NOT NULL, threshold REAL,
    pin TEXT DEFAULT '', keyword TEXT DEFAULT '', product_key TEXT DEFAULT '', enabled INTEGER DEFAULT 1,
    created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS alerts(
    id INTEGER PRIMARY KEY, rule_id INTEGER, project_id INTEGER, session_id INTEGER, message TEXT NOT NULL,
    created_at TEXT NOT NULL, is_read INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS schedules(
    id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL UNIQUE, interval_minutes INTEGER NOT NULL,
    label TEXT NOT NULL, enabled INTEGER DEFAULT 1, next_run TEXT, last_run TEXT, last_session_id INTEGER);
"""


def now_iso() -> str:
    return datetime.now().replace(microsecond=0).isoformat(sep=" ")


class Database:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(SCHEMA)
        self.conn.execute("INSERT OR IGNORE INTO meta(key,value) VALUES('schema_version',?)", (str(SCHEMA_VERSION),))
        self.conn.commit()

    # ------------------------------------------------------------ basics
    @contextmanager
    def tx(self):
        """Atomic transaction."""
        with self._lock:
            try:
                self.conn.execute("BEGIN")
                yield self.conn
                self.conn.execute("COMMIT")
            except Exception:
                self.conn.execute("ROLLBACK")
                raise

    def q(self, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self.conn.execute(sql, tuple(params)).fetchall()

    def one(self, sql: str, params: Iterable[Any] = ()) -> Optional[sqlite3.Row]:
        with self._lock:
            return self.conn.execute(sql, tuple(params)).fetchone()

    def exec(self, sql: str, params: Iterable[Any] = ()) -> int:
        with self._lock:
            cur = self.conn.execute(sql, tuple(params))
            self.conn.commit()
            return cur.lastrowid

    def close(self):
        with self._lock:
            self.conn.close()

    def backup(self, dest: str | Path) -> Path:
        dest = Path(dest)
        with self._lock:
            target = sqlite3.connect(str(dest))
            self.conn.backup(target)
            target.close()
        return dest

    @staticmethod
    def restore(src: str | Path, db_path: str | Path) -> None:
        """Validate a backup and copy it over the live DB path (call with DB closed)."""
        test = sqlite3.connect(str(src))
        try:
            tables = {r[0] for r in test.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"projects", "sessions", "products"} <= tables:
                raise ValueError("Not a Blinkit Intelligence Pro database backup")
            if test.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("Backup failed integrity check")
        finally:
            test.close()
        shutil.copyfile(src, db_path)

    # ------------------------------------------------------------ projects
    def projects(self) -> list[sqlite3.Row]:
        return self.q("SELECT * FROM projects ORDER BY name")

    def project(self, pid: int) -> Optional[sqlite3.Row]:
        return self.one("SELECT * FROM projects WHERE id=?", (pid,))

    def create_project(self, name: str, description: str = "") -> int:
        return self.exec("INSERT INTO projects(name, description, created_at) VALUES(?,?,?)",
                         (name.strip(), description, now_iso()))

    def save_project_config(self, pid: int, keywords: list[str], pins: list[str], negatives: dict | None = None):
        self.exec("UPDATE projects SET keywords_json=?, pins_json=?, negatives_json=COALESCE(?, negatives_json) WHERE id=?",
                  (json.dumps(keywords), json.dumps(pins), json.dumps(negatives) if negatives is not None else None, pid))

    def ensure_default_project(self) -> int:
        r = self.one("SELECT id FROM projects ORDER BY id LIMIT 1")
        return r["id"] if r else self.create_project("My First Project", "Default project")

    def delete_project(self, pid: int):
        with self.tx() as c:
            for t in ("products", "match_decisions", "alert_rules", "alerts", "schedules"):
                c.execute(f"DELETE FROM {t} WHERE project_id=?", (pid,))
            sids = [r[0] for r in c.execute("SELECT id FROM sessions WHERE project_id=?", (pid,))]
            for sid in sids:
                for t in ("tasks", "errors", "exec_log", "serviceability_log"):
                    c.execute(f"DELETE FROM {t} WHERE session_id=?", (sid,))
            c.execute("DELETE FROM sessions WHERE project_id=?", (pid,))
            c.execute("DELETE FROM keyword_lists WHERE project_id=?", (pid,))
            c.execute("DELETE FROM projects WHERE id=?", (pid,))

    # ------------------------------------------------------------ keyword lists
    def save_keyword_list(self, pid: int, name: str, group: str, keywords: list[str]):
        self.exec("INSERT INTO keyword_lists(project_id,name,group_name,keywords_json,created_at) VALUES(?,?,?,?,?) "
                  "ON CONFLICT(project_id,name) DO UPDATE SET group_name=excluded.group_name, keywords_json=excluded.keywords_json",
                  (pid, name, group, json.dumps(keywords), now_iso()))

    def keyword_lists(self, pid: int) -> list[sqlite3.Row]:
        return self.q("SELECT * FROM keyword_lists WHERE project_id=? ORDER BY group_name, name", (pid,))

    # ------------------------------------------------------------ sessions & tasks
    def create_session(self, pid: int, keywords: list[str], pins: list[str], trigger: str = "manual") -> int:
        with self.tx() as c:
            cur = c.execute("INSERT INTO sessions(project_id, started_at, status, keywords_json, pins_json, trigger) "
                            "VALUES(?,?,?,?,?,?)", (pid, now_iso(), "running", json.dumps(keywords), json.dumps(pins), trigger))
            sid = cur.lastrowid
            c.executemany("INSERT OR IGNORE INTO tasks(session_id, pin, keyword) VALUES(?,?,?)",
                          [(sid, p, k) for p in pins for k in keywords])
        return sid

    def set_session_status(self, sid: int, status: str, finished: bool = False):
        self.exec("UPDATE sessions SET status=?, finished_at=CASE WHEN ? THEN ? ELSE finished_at END WHERE id=?",
                  (status, 1 if finished else 0, now_iso(), sid))

    def session(self, sid: int):
        return self.one("SELECT * FROM sessions WHERE id=?", (sid,))

    def sessions(self, pid: Optional[int] = None, limit: int = 200):
        if pid:
            return self.q("SELECT * FROM sessions WHERE project_id=? ORDER BY id DESC LIMIT ?", (pid, limit))
        return self.q("SELECT * FROM sessions ORDER BY id DESC LIMIT ?", (limit,))

    def resumable_sessions(self, pid: int):
        return self.q("SELECT s.* FROM sessions s WHERE s.project_id=? AND s.status IN ('running','stopped','paused','interrupted') "
                      "AND EXISTS(SELECT 1 FROM tasks t WHERE t.session_id=s.id AND t.status IN ('pending','running','failed')) "
                      "ORDER BY s.id DESC", (pid,))

    def mark_interrupted(self):
        """On startup: sessions left 'running' by a crash become resumable checkpoints."""
        self.exec("UPDATE tasks SET status='pending' WHERE status='running'")
        self.exec("UPDATE sessions SET status='interrupted' WHERE status IN ('running','paused')")

    def tasks(self, sid: int, statuses: Optional[list[str]] = None):
        if statuses:
            ph = ",".join("?" * len(statuses))
            return self.q(f"SELECT * FROM tasks WHERE session_id=? AND status IN ({ph}) ORDER BY id", (sid, *statuses))
        return self.q("SELECT * FROM tasks WHERE session_id=? ORDER BY id", (sid,))

    def task_counts(self, sid: int) -> dict[str, int]:
        return {r["status"]: r["n"] for r in self.q("SELECT status, COUNT(*) n FROM tasks WHERE session_id=? GROUP BY status", (sid,))}

    def reset_failed_tasks(self, sid: int) -> int:
        with self._lock:
            cur = self.conn.execute("UPDATE tasks SET status='pending', error='' WHERE session_id=? AND status='failed'", (sid,))
            self.conn.commit()
            return cur.rowcount

    def start_task(self, tid: int):
        self.exec("UPDATE tasks SET status='running', attempts=attempts+1, started_at=? WHERE id=?", (now_iso(), tid))

    def requeue_task(self, tid: int):
        self.exec("UPDATE tasks SET status='pending' WHERE id=?", (tid,))

    def finish_task(self, tid: int, status: str, serviceability: str = "", availability: str = "",
                    tech_state: str = "", delivery_eta: str = "", products_found: int = 0, matched: int = 0,
                    error: str = "", product_rows: Optional[list[dict]] = None):
        """Persist a task result and its product observations in ONE transaction."""
        with self.tx() as c:
            if product_rows:
                cols = list(product_rows[0].keys())
                c.executemany(
                    f"INSERT OR IGNORE INTO products({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
                    [tuple(r[k] for k in cols) for r in product_rows])
            c.execute("UPDATE tasks SET status=?, serviceability=?, availability=?, tech_state=?, delivery_eta=?, "
                      "products_found=?, matched=?, error=?, finished_at=? WHERE id=?",
                      (status, serviceability, availability, tech_state, delivery_eta, products_found, matched,
                       error[:1000], now_iso(), tid))

    # ------------------------------------------------------------ logs
    def log(self, sid: Optional[int], level: str, message: str):
        self.exec("INSERT INTO exec_log(session_id, level, message, at) VALUES(?,?,?,?)", (sid, level, message[:2000], now_iso()))

    def error(self, sid: Optional[int], tid: Optional[int], pin: str, keyword: str, kind: str, message: str):
        self.exec("INSERT INTO errors(session_id, task_id, pin, keyword, kind, message, at) VALUES(?,?,?,?,?,?,?)",
                  (sid, tid, pin, keyword, kind, message[:2000], now_iso()))

    def log_serviceability(self, sid: Optional[int], pin: str, status: str, detail: str = "", eta: str = ""):
        self.exec("INSERT INTO serviceability_log(session_id, pin, status, detail, delivery_eta, checked_at) VALUES(?,?,?,?,?,?)",
                  (sid, pin, status, detail[:1000], eta, now_iso()))

    # ------------------------------------------------------------ locations
    def save_location(self, pin: str, city: str, district: str, state: str, area: str, localities: list[str],
                      postal_valid: Optional[bool], source: str):
        self.exec("INSERT INTO locations(pin,city,district,state,area,localities_json,postal_valid,source,updated_at) "
                  "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(pin) DO UPDATE SET city=excluded.city, district=excluded.district, "
                  "state=excluded.state, area=excluded.area, localities_json=excluded.localities_json, "
                  "postal_valid=excluded.postal_valid, source=excluded.source, updated_at=excluded.updated_at",
                  (pin, city, district, state, area, json.dumps(localities), None if postal_valid is None else int(postal_valid),
                   source, now_iso()))

    def location(self, pin: str):
        return self.one("SELECT * FROM locations WHERE pin=?", (pin,))

    def latest_serviceability(self):
        return self.q("SELECT l.* FROM serviceability_log l JOIN (SELECT pin, MAX(id) mid FROM serviceability_log GROUP BY pin) m "
                      "ON l.id=m.mid ORDER BY l.pin")

    # ------------------------------------------------------------ match decisions
    def set_decision(self, pid: int, keyword: str, pkey: str, decision: str):
        self.exec("INSERT INTO match_decisions(project_id,keyword,product_key,decision,updated_at) VALUES(?,?,?,?,?) "
                  "ON CONFLICT(project_id,keyword,product_key) DO UPDATE SET decision=excluded.decision, updated_at=excluded.updated_at",
                  (pid, keyword.lower().strip(), pkey, decision, now_iso()))
        # Apply retroactively to stored observations so reports reflect the user's correction.
        flag = 1 if decision == "approved" else 0
        if decision in ("approved", "rejected"):
            self.exec("UPDATE products SET is_match=? WHERE project_id=? AND lower(keyword)=? AND product_key=?",
                      (flag, pid, keyword.lower().strip(), pkey))

    def decisions(self, pid: int) -> dict[tuple[str, str], str]:
        return {(r["keyword"], r["product_key"]): r["decision"]
                for r in self.q("SELECT * FROM match_decisions WHERE project_id=?", (pid,))}
