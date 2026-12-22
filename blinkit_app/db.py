"""SQLite store. Every (session, PIN, keyword) task is a checkpoint, so a stop or crash never loses finished work."""
from __future__ import annotations

import os
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from .models import IN_STOCK, OUT_OF_STOCK, UNAVAILABLE, UNSERVICEABLE, now_iso

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects(id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, keywords TEXT DEFAULT '',
  pins TEXT DEFAULT '', negatives TEXT DEFAULT '', created TEXT);
CREATE TABLE IF NOT EXISTS sessions(id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, started TEXT, ended TEXT,
  state TEXT, source TEXT DEFAULT 'Live', message TEXT DEFAULT '', report TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS tasks(id INTEGER PRIMARY KEY, session_id INTEGER NOT NULL, pin TEXT, keyword TEXT,
  state TEXT DEFAULT 'pending', status TEXT, city TEXT DEFAULT '', area TEXT DEFAULT '', message TEXT DEFAULT '',
  checked TEXT, UNIQUE(session_id, pin, keyword));
CREATE TABLE IF NOT EXISTS products(id INTEGER PRIMARY KEY, task_id INTEGER NOT NULL, session_id INTEGER NOT NULL,
  pin TEXT, keyword TEXT, product_id TEXT, name TEXT, unit TEXT, brand TEXT, mrp REAL, price REAL, discount REAL,
  delivery TEXT, eta INTEGER, in_stock INTEGER, sponsored INTEGER, image TEXT, score INTEGER, reason TEXT,
  is_match INTEGER, ts TEXT, UNIQUE(task_id, product_id));
CREATE INDEX IF NOT EXISTS p_hist ON products(product_id, pin, keyword, session_id);
CREATE INDEX IF NOT EXISTS p_sess ON products(session_id, is_match);
CREATE TABLE IF NOT EXISTS locations(pin TEXT PRIMARY KEY, city TEXT, area TEXT, serviceable INTEGER, address TEXT,
  note TEXT, checked TEXT);
CREATE TABLE IF NOT EXISTS decisions(keyword TEXT, product_id TEXT, approved INTEGER, PRIMARY KEY(keyword, product_id));
CREATE TABLE IF NOT EXISTS lists(name TEXT PRIMARY KEY, grp TEXT DEFAULT '', keywords TEXT);
CREATE TABLE IF NOT EXISTS schedules(id INTEGER PRIMARY KEY, project_id INTEGER, minutes INTEGER, enabled INTEGER DEFAULT 1,
  next_run REAL, last_run REAL);
CREATE TABLE IF NOT EXISTS rules(id INTEGER PRIMARY KEY, kind TEXT, threshold REAL DEFAULT 0, pin TEXT DEFAULT '',
  keyword TEXT DEFAULT '', enabled INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS alerts(id INTEGER PRIMARY KEY, ts TEXT, session_id INTEGER, kind TEXT, message TEXT, seen INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS logs(id INTEGER PRIMARY KEY, session_id INTEGER, ts TEXT, level TEXT, message TEXT);
"""
RULES = {"price_drop": ("Price drops by at least", "%"), "price_rise": ("Price rises by at least", "%"),
         "discount": ("Discount changes by at least", "points"), "back": ("Back in stock", ""), "out": ("Goes out of stock", ""),
         "slow": ("Delivery takes longer than", "min"), "eta": ("Delivery time changes by at least", "min"),
         "gone": ("Disappears from results", "")}


def data_dir() -> Path:
    d = Path(os.environ.get("BDE_DATA") or Path(os.environ.get("LOCALAPPDATA", Path.home())) / "BlinkitDataExtractor")
    d.mkdir(parents=True, exist_ok=True)
    return d


def ago(hours: float) -> str:
    return (datetime.now().astimezone() - timedelta(hours=hours)).isoformat(timespec="seconds")


class DB:
    def __init__(self, path: Path | None = None):
        self.path = Path(path or data_dir() / "data.db")
        self.lock = threading.RLock()
        self.c = sqlite3.connect(self.path, check_same_thread=False, timeout=15)
        self.c.row_factory = sqlite3.Row
        self.c.execute("PRAGMA journal_mode=WAL")
        self.c.executescript(SCHEMA)
        with self.lock, self.c:  # sessions cut off by a crash become resumable
            self.c.execute("UPDATE sessions SET state='Interrupted' WHERE state='Running'")
            if not self.c.execute("SELECT 1 FROM projects").fetchone():
                self.c.execute("INSERT INTO projects(name,created) VALUES('My project',?)", (now_iso(),))
                self.c.executemany("INSERT INTO rules(kind,threshold) VALUES(?,?)", [("price_drop", 5), ("back", 0), ("out", 0)])

    def q(self, sql: str, *a) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.c.execute(sql, a)]

    def one(self, sql: str, *a) -> dict | None:
        r = self.q(sql, *a)
        return r[0] if r else None

    def x(self, sql: str, *a) -> int:
        with self.lock, self.c:
            return self.c.execute(sql, a).lastrowid

    # ---- sessions -----------------------------------------------------------------------------------------
    def new_session(self, project: int, pins: list[str], kws: list[str], source="Live") -> int:
        with self.lock, self.c:
            sid = self.c.execute("INSERT INTO sessions(project_id,started,state,source) VALUES(?,?,'Running',?)",
                                 (project, now_iso(), source)).lastrowid
            self.c.executemany("INSERT INTO tasks(session_id,pin,keyword) VALUES(?,?,?)", [(sid, p, k) for p in pins for k in kws])
        return sid

    def save_task(self, sid: int, pin: str, kw: str, status: str, city: str, area: str, items: list[dict], partial=False):
        ts = now_iso()
        with self.lock, self.c:
            tid = self.c.execute("SELECT id FROM tasks WHERE session_id=? AND pin=? AND keyword=?", (sid, pin, kw)).fetchone()[0]
            self.c.execute("DELETE FROM products WHERE task_id=?", (tid,))
            self.c.executemany(
                "INSERT OR IGNORE INTO products(task_id,session_id,pin,keyword,product_id,name,unit,brand,mrp,price,discount,delivery,"
                "eta,in_stock,sponsored,image,score,reason,is_match,ts) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [(tid, sid, pin, kw, p["id"], p["name"], p["unit"], p["brand"], p["mrp"], p["price"], p["discount"], p["delivery"],
                  p["eta"], int(p["in_stock"]), int(p["sponsored"]), p["image"], p["score"], p["reason"], int(p["match"]), ts) for p in items])
            self.c.execute("UPDATE tasks SET state=?,status=?,city=?,area=?,message='',checked=? WHERE id=?",
                           ("partial" if partial else "done", status, city, area, ts, tid))

    def fail_task(self, sid, pin, kw, why):
        self.x("UPDATE tasks SET state='failed',message=?,checked=? WHERE session_id=? AND pin=? AND keyword=?", why, now_iso(), sid, pin, kw)

    def end_session(self, sid: int, state: str, message=""):
        self.x("UPDATE sessions SET ended=?,state=?,message=? WHERE id=?", now_iso(), state, message, sid)

    def open_tasks(self, sid: int, states=("pending", "partial", "failed")) -> list[tuple[str, str]]:
        return [(r["pin"], r["keyword"]) for r in
                self.q(f"SELECT pin,keyword FROM tasks WHERE session_id=? AND state IN ({','.join('?' * len(states))}) ORDER BY id", sid, *states)]

    def save_location(self, loc):
        self.x("INSERT OR REPLACE INTO locations VALUES(?,?,?,?,?,?,?)", loc.pin, loc.city, loc.area, int(loc.serviceable),
               loc.address, loc.note, now_iso())

    def decide(self, keyword: str, product_id: str, approved: bool):
        """Record a user's approve/reject and apply it to everything already stored."""
        kw = keyword.casefold()
        with self.lock, self.c:
            self.c.execute("INSERT OR REPLACE INTO decisions VALUES(?,?,?)", (kw, product_id, int(approved)))
            self.c.execute("UPDATE products SET is_match=?,reason=? WHERE product_id=? AND lower(keyword)=?",
                           (int(approved), "Approved by you" if approved else "Rejected by you", product_id, kw))
            self.c.execute(
                """UPDATE tasks SET status=(SELECT CASE WHEN COALESCE(SUM(is_match),0)=0 THEN ? WHEN SUM(is_match*in_stock)>0 THEN ?
                   ELSE ? END FROM products p WHERE p.task_id=tasks.id)
                   WHERE status<>? AND id IN (SELECT task_id FROM products WHERE product_id=? AND lower(keyword)=?)""",
                (UNAVAILABLE, IN_STOCK, OUT_OF_STOCK, UNSERVICEABLE, product_id, kw))

    def decisions(self) -> dict[tuple[str, str], bool]:
        return {(r["keyword"], r["product_id"]): bool(r["approved"]) for r in self.q("SELECT * FROM decisions")}

    def delete_project(self, pid: int):
        with self.lock, self.c:
            for t in ("products", "tasks", "alerts", "logs"):
                self.c.execute(f"DELETE FROM {t} WHERE session_id IN (SELECT id FROM sessions WHERE project_id=?)", (pid,))
            self.c.execute("DELETE FROM sessions WHERE project_id=?", (pid,))
            self.c.execute("DELETE FROM schedules WHERE project_id=?", (pid,))
            self.c.execute("DELETE FROM projects WHERE id=?", (pid,))

    # ---- queries ------------------------------------------------------------------------------------------
    @staticmethod
    def scope(project=None, session=None, since=None, until=None, pin=None, keyword=None) -> tuple[str, list]:
        w, v = ["1=1"], []
        for cond, val in (("s.project_id=?", project), ("t.session_id=?", session), ("t.checked>=?", since), ("t.checked<=?", until),
                          ("t.pin=?", pin), ("t.keyword=?", keyword)):
            if val not in (None, ""):
                w.append(cond)
                v.append(val)
        return " AND ".join(w), v

    def rows(self, **scope) -> list[dict]:
        """Finished tasks joined to their matches; a task without a match gives one row with no product."""
        w, v = self.scope(**scope)
        return self.q(f"""SELECT t.id task_id,t.session_id,t.pin,t.city,t.area,t.keyword,t.status task_status,t.checked,p.id pid,p.product_id,
            p.name,p.unit,p.brand,p.mrp,p.price,p.discount,p.delivery,p.eta,p.in_stock,p.score
            FROM tasks t JOIN sessions s ON s.id=t.session_id LEFT JOIN products p ON p.task_id=t.id AND p.is_match=1
            WHERE t.state IN ('done','partial') AND {w} ORDER BY t.session_id DESC,t.id,p.id""", *v)

    def latest(self, project: int, matched=True) -> list[dict]:
        """Products from the most recent finished check of each PIN x keyword."""
        return self.q(f"""WITH last AS (SELECT t.id, ROW_NUMBER() OVER (PARTITION BY t.pin,t.keyword ORDER BY t.id DESC) n
              FROM tasks t JOIN sessions s ON s.id=t.session_id WHERE s.project_id=? AND t.state='done')
            SELECT p.*,t.city,t.area,t.status task_status,t.checked FROM last JOIN tasks t ON t.id=last.id JOIN products p ON p.task_id=t.id
            WHERE last.n=1 {'AND p.is_match=1' if matched else ''} ORDER BY p.keyword,p.name,p.pin""", project)

    def latest_tasks(self, project: int) -> list[dict]:
        return self.q("""SELECT * FROM (SELECT t.*, ROW_NUMBER() OVER (PARTITION BY t.pin,t.keyword ORDER BY t.id DESC) n FROM tasks t
            JOIN sessions s ON s.id=t.session_id WHERE s.project_id=? AND t.state='done') WHERE n=1""", project)

    def changes(self, project: int, since=None, until=None, session=None, pin=None, keyword=None, limit=50000) -> list[dict]:
        """Compare each finished check with the previous one of the same PIN x keyword."""
        w, v = self.scope(session=session, since=since, until=until, pin=pin, keyword=keyword)
        cte = f"""WITH pairs AS MATERIALIZED (SELECT * FROM (SELECT t.id,t.session_id,t.pin,t.keyword,t.city,t.checked,
              LAG(t.id) OVER w prev, LAG(t.checked) OVER w prev_at FROM tasks t JOIN sessions s ON s.id=t.session_id
              WHERE s.project_id=? AND t.state='done' AND t.status<>'Unserviceable' WINDOW w AS (PARTITION BY t.pin,t.keyword ORDER BY t.id)) t
            WHERE prev IS NOT NULL AND {w})"""
        found = self.q(cte + """ SELECT t.*,o.id oid,n.id nid FROM pairs t CROSS JOIN products n ON n.task_id=t.id AND n.is_match=1
              LEFT JOIN products o ON o.task_id=t.prev AND o.product_id=n.product_id AND o.is_match=1
              WHERE o.id IS NULL OR o.price IS NOT n.price OR o.mrp IS NOT n.mrp OR o.in_stock<>n.in_stock OR o.eta<>n.eta
            UNION ALL SELECT t.*,o.id,NULL FROM pairs t CROSS JOIN products o ON o.task_id=t.prev AND o.is_match=1
              LEFT JOIN products n ON n.task_id=t.id AND n.product_id=o.product_id AND n.is_match=1 WHERE n.id IS NULL
            ORDER BY 1 DESC LIMIT ?""", project, *v, limit)
        ids = sorted({i for r in found for i in (r["oid"], r["nid"]) if i})
        prod = {}
        for i in range(0, len(ids), 900):
            part = ids[i:i + 900]
            prod.update((p["id"], p) for p in self.q(f"SELECT * FROM products WHERE id IN ({','.join('?' * len(part))})", *part))
        out = []
        for t in found:
            a, b = prod.get(t["oid"]), prod.get(t["nid"])
            kinds, pct = [], None
            if a and b:
                if a["price"] and b["price"] and a["price"] != b["price"]:
                    pct = (b["price"] - a["price"]) / a["price"]
                    kinds.append("Price decrease" if pct < 0 else "Price increase")
                if a["mrp"] != b["mrp"]:
                    kinds.append("MRP change")
                if a["in_stock"] != b["in_stock"]:
                    kinds.append("Back in stock" if b["in_stock"] else "Went out of stock")
                if a["eta"] and b["eta"] and a["eta"] != b["eta"]:
                    kinds.append("Delivery change")
            else:
                kinds.append("New in results" if b else "Not in results")
            if kinds:
                out.append({"product_id": (b or a)["product_id"], "name": (b or a)["name"], "unit": (b or a)["unit"], "pin": t["pin"], "city": t["city"],
                            "keyword": t["keyword"], "prev_at": t["prev_at"], "at": t["checked"], "old": a, "new": b, "pct": pct,
                            "kinds": kinds, "session_id": t["session_id"]})
        return out

    def history(self, project: int, product_id: str) -> list[dict]:
        return self.q("""SELECT p.pin,MAX(p.ts) ts,MIN(p.price) price,MIN(p.mrp) mrp,MAX(p.in_stock) in_stock FROM products p
            JOIN sessions s ON s.id=p.session_id WHERE s.project_id=? AND p.product_id=? AND p.is_match=1
            GROUP BY p.pin,p.session_id ORDER BY p.session_id""", project, product_id)

    # ---- alerts -------------------------------------------------------------------------------------------
    def evaluate_alerts(self, sid: int) -> list[str]:
        project = self.one("SELECT project_id FROM sessions WHERE id=?", sid)["project_id"]
        found: list[tuple[str, str]] = []
        changes = self.changes(project, session=sid)
        for r in self.q("SELECT * FROM rules WHERE enabled=1"):
            k, th = r["kind"], r["threshold"] or 0

            def scoped(o, r=r):
                return (not r["pin"] or o["pin"] == r["pin"]) and (not r["keyword"] or o["keyword"].casefold() == r["keyword"].casefold())
            if k == "slow":
                for p in filter(scoped, self.q("SELECT * FROM products WHERE session_id=? AND is_match=1 AND in_stock=1 AND eta>?", sid, th)):
                    found.append((k, f"{p['name']} ({p['unit']}) at {p['pin']}: delivery {p['eta']} min"))
                continue
            for c in filter(scoped, changes):
                a, b, what = c["old"], c["new"], f"{c['name']} ({c['unit']}) at {c['pin']}"
                if k in ("price_drop", "price_rise"):
                    move = (c["pct"] or 0) * (-100 if k == "price_drop" else 100)
                    if move > 0 and move >= th:
                        found.append((k, f"{what}: ₹{a['price']:g} → ₹{b['price']:g} ({c['pct']:+.1%})"))
                elif k == "discount" and a and b and abs((b["discount"] or 0) - (a["discount"] or 0)) * 100 >= max(th, .1):
                    found.append((k, f"{what}: discount {a['discount'] or 0:.0%} → {b['discount'] or 0:.0%}"))
                elif k == "back" and "Back in stock" in c["kinds"]:
                    found.append((k, f"{what}: back in stock"))
                elif k == "out" and "Went out of stock" in c["kinds"]:
                    found.append((k, f"{what}: out of stock"))
                elif k == "eta" and a and b and a["eta"] and b["eta"] and abs(a["eta"] - b["eta"]) >= max(th, 1):
                    found.append((k, f"{what}: delivery {a['eta']} → {b['eta']} min"))
                elif k == "gone" and "Not in results" in c["kinds"]:
                    found.append((k, f"{what}: no longer in results"))
        found = list(dict.fromkeys(found))
        with self.lock, self.c:
            self.c.executemany("INSERT INTO alerts(ts,session_id,kind,message) VALUES(?,?,?,?)", [(now_iso(), sid, k, m) for k, m in found])
        return [m for _, m in found]

    # ---- schedules ----------------------------------------------------------------------------------------
    def due(self) -> dict | None:
        return self.one("SELECT * FROM schedules WHERE enabled=1 AND next_run<=? ORDER BY next_run LIMIT 1", time.time())

    def ran(self, schedule: dict):
        """Overdue runs collapse into one."""
        now = time.time()
        self.x("UPDATE schedules SET last_run=?,next_run=? WHERE id=?", now, now + schedule["minutes"] * 60, schedule["id"])

    # ---- maintenance --------------------------------------------------------------------------------------
    def backup(self, dest: Path):
        with self.lock:
            out = sqlite3.connect(dest)
            try:
                self.c.backup(out)
            finally:
                out.close()

    def restore(self, src: Path):
        """Check the file first; keep a copy of the current data beside it."""
        test = None
        try:
            test = sqlite3.connect(f"{Path(src).resolve().as_uri()}?mode=ro", uri=True)
            ok = test.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            names = {r[0] for r in test.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not ok or not {"projects", "sessions", "tasks", "products"} <= names:
                raise ValueError("This is not a valid backup of this app.")
            with self.lock:
                self.backup(self.path.with_name(f"before_restore_{datetime.now():%Y%m%d_%H%M%S}.db"))
                test.backup(self.c)
                self.c.executescript(SCHEMA)
        except sqlite3.DatabaseError as e:
            raise ValueError("This is not a valid backup of this app.") from e
        finally:
            if test:
                test.close()
