"""Glue between the engine and the database: runs, HAR import, input files. No GUI imports."""
from __future__ import annotations

import base64
import csv
import json
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from openpyxl import load_workbook

from . import pincodes
from .db import DB
from .engine import Config, Engine, eta_minutes, parse_product
from .models import IN_STOCK, OUT_OF_STOCK, UNAVAILABLE, now_iso
from .relevance import THRESHOLD, judge
from .reporting import save_workbook


def parse_negatives(text: str) -> dict[str, tuple[str, ...]]:
    """'pillow, dog' applies to all keywords; 'milk: powder, bread' to one."""
    out: dict[str, list[str]] = {}
    for line in text.splitlines():
        key, sep, words = line.partition(":")
        if not sep:
            key, words = "*", line
        vals = [w.strip() for w in words.split(",") if w.strip()]
        if vals:
            out.setdefault(" ".join(key.casefold().split()) or "*", []).extend(vals)
    return {k: tuple(v) for k, v in out.items()}


class Sink:
    def __init__(self, db: DB, sid: int | None):
        self.db, self.sid = db, sid

    def location(self, loc):
        self.db.save_location(loc)

    def task(self, loc, kw, status, items, partial):
        self.db.save_task(self.sid, loc.pin, kw, status, loc.city, loc.area, items, partial)

    def failed(self, pin, kw, why):
        if self.sid:
            self.db.fail_task(self.sid, pin, kw, why)


class Run:
    """One extraction (or location check). run() blocks: call it on a worker thread."""

    def __init__(self, db: DB, emit, opts: dict, sid: int | None = None, pins: list[str] | None = None, only=None):
        self.db, self.emit, self.opts, self.sid = db, emit, opts, sid
        tasks = []
        neg = ""
        if sid:
            tasks = db.open_tasks(sid, only) if only else db.open_tasks(sid)
            neg = db.one("SELECT p.negatives FROM projects p JOIN sessions s ON s.project_id=p.id WHERE s.id=?", sid)["negatives"] or ""
            db.x("UPDATE sessions SET state='Running' WHERE id=?", sid)
        self.locate = sid is None
        self.alerts: list[str] = []
        self.report: Path | None = None
        self.engine = Engine(Config(
            keywords=list(dict.fromkeys(k for _, k in tasks)), pins=pins or list(dict.fromkeys(p for p, _ in tasks)), output=None,
            workers=opts["workers"], speed=opts["speed"], background=opts["background"], tasks=None if self.locate else tasks,
            threshold=opts["threshold"], max_pages=opts["max_pages"], attempts=opts["attempts"], negatives=parse_negatives(neg),
            decisions=db.decisions(), locate_only=self.locate), self._event, Sink(db, sid))

    def _event(self, kind, data):
        if kind == "log" and self.sid:
            self.db.x("INSERT INTO logs(session_id,ts,level,message) VALUES(?,?,?,?)", self.sid, now_iso(), *data)
        self.emit(kind, data)

    def run(self):
        e = self.engine
        e.run()
        if self.locate:
            return
        left = len(self.db.open_tasks(self.sid, ("pending", "partial")))
        state = "Stopped" if left and e._stop.is_set() else "Interrupted" if left else "Completed"
        self.db.end_session(self.sid, state, e.fatal or "")
        self.alerts = self.db.evaluate_alerts(self.sid)
        for m in self.alerts:
            self._event("log", ("warn", f"Alert: {m}"))
        self.write_report()

    def write_report(self):
        s = self.db.one("SELECT * FROM sessions WHERE id=?", self.sid)
        if not self.db.one("SELECT 1 FROM tasks WHERE session_id=? AND state IN ('done','partial','failed')", self.sid):
            self._event("log", ("warn", "Nothing was collected, so no report was created."))
            return
        try:
            self.report = save_workbook(self.db, Path(self.opts["out"]) / f"Blinkit_Run{self.sid}_{datetime.now():%Y-%m-%d_%H%M%S}.xlsx",
                                        s["project_id"], session=self.sid)
            self.db.x("UPDATE sessions SET report=? WHERE id=?", str(self.report), self.sid)
            self._event("log", ("ok", f"Report saved: {self.report}"))
        except OSError as e:
            self._event("log", ("error", f"The data is saved, but the Excel report could not be written: {e}"))


def import_har(db: DB, project: int, path: Path, pin: str, threshold: int = THRESHOLD) -> tuple[int, int]:
    """Read Blinkit searches from a network log saved in the user's own browser. Returns (session id, products)."""
    if Path(path).stat().st_size > 300_000_000:
        raise ValueError("This file is too large (300 MB at most).")
    try:
        entries = json.loads(Path(path).read_text(encoding="utf-8-sig"))["log"]["entries"]
    except (ValueError, KeyError, TypeError) as e:
        raise ValueError("This is not a valid HAR file.") from e
    found: dict[str, dict[str, dict]] = {}
    neg = parse_negatives(db.one("SELECT negatives FROM projects WHERE id=?", project)["negatives"] or "")
    said = db.decisions()
    for en in entries:
        u = urlsplit((en.get("request") or {}).get("url", ""))
        if u.hostname not in ("blinkit.com", "www.blinkit.com") or not u.path.startswith("/v1/layout/search"):
            continue
        q = parse_qs(u.query)
        kw = " ".join((q.get("actual_query") or q.get("q") or [""])[0].split())
        body = ((en.get("response") or {}).get("content") or {})
        try:
            text = body.get("text") or ""
            j = json.loads(base64.b64decode(text) if body.get("encoding") == "base64" else text)
            snippets = j["response"]["snippets"] or []
        except (ValueError, KeyError, TypeError):
            continue
        if not kw:
            continue
        items = found.setdefault(kw, {})
        for sn in snippets:
            p = parse_product(sn)
            if p and p["id"] not in items:
                key = kw.casefold()
                p["score"], p["reason"] = judge(kw, p["name"], p["unit"], p["brand"], neg.get("*", ()) + neg.get(key, ()))
                p["match"] = said.get((key, p["id"]), p["score"] >= threshold)
                p["delivery"] = "Out of Stock" if not p["in_stock"] else p["eta_text"].upper() if p["eta_text"][:1].isdigit() else "Not shown"
                p["eta"] = eta_minutes(p["delivery"])
                items[p["id"]] = p
    if not found:
        raise ValueError("No Blinkit search results in this file. Save it with 'Save all as HAR with content' after searching.")
    info = pincodes.lookup(pin)
    sid = db.new_session(project, [pin], list(found), "HAR import")
    for kw, items in found.items():
        m = [p for p in items.values() if p["match"]]
        db.save_task(sid, pin, kw, UNAVAILABLE if not m else IN_STOCK if any(p["in_stock"] for p in m) else OUT_OF_STOCK,
                     info.city if info else "", info.area if info else "", list(items.values()))
    db.end_session(sid, "Completed")
    return sid, sum(map(len, found.values()))


def read_column(path: Path) -> list[str]:
    """First column of a CSV, TXT or XLSX file, without its heading."""
    path = Path(path)
    if path.stat().st_size > 10_000_000:
        raise ValueError("This file is too large (10 MB at most).")
    if path.suffix.lower() == ".xlsx":
        wb = load_workbook(path, read_only=True, data_only=True)
        try:
            vals = [r[0] for r in wb.worksheets[0].iter_rows(values_only=True) if r]
        finally:
            wb.close()
    else:
        with open(path, newline="", encoding="utf-8-sig", errors="replace") as f:
            vals = [r[0] for r in csv.reader(f) if r]
    out = [str(int(v)) if isinstance(v, float) and v.is_integer() else str(v).strip() for v in vals if v not in (None, "")]
    heads = {"keyword", "keywords", "search keyword", "pin", "pin code", "pin codes", "pincode", "product", "products"}
    return out[1:] if out and out[0].casefold() in heads else out
