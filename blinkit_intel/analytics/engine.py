"""Analytics Engine: KPIs, current views, cross-PIN comparison, change detection, history."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Optional

from ..db.database import Database
from ..integration.parser import eta_minutes

BUSINESS = ("In Stock", "Out of Stock", "Product Unavailable", "Unserviceable")


def latest_products(db: Database, pid: int, *, matched_only: bool = True, session_id: Optional[int] = None,
                    filters: Optional[dict] = None) -> list[dict]:
    """Latest observation per (product_key, pin) - or all rows of one session."""
    where = ["p.project_id=?"]
    params: list = [pid]
    if matched_only:
        where.append("p.is_match=1")
    if session_id:
        where.append("p.session_id=?")
        params.append(session_id)
        base = f"SELECT p.* FROM products p WHERE {' AND '.join(where)}"
    else:
        base = (f"SELECT * FROM (SELECT p.*, ROW_NUMBER() OVER (PARTITION BY p.product_key, p.pin, lower(p.keyword) "
                f"ORDER BY p.observed_at DESC, p.id DESC) rn FROM products p WHERE {' AND '.join(where)}) WHERE rn=1")
    rows = [dict(r) for r in db.q(base + " ORDER BY name, pin", params)]
    f = filters or {}
    def ok(r):
        if f.get("brand") and f["brand"].lower() not in (r["brand"] or "").lower():
            return False
        if f.get("category") and f["category"].lower() not in (r["category"] or "").lower():
            return False
        if f.get("name") and f["name"].lower() not in r["name"].lower():
            return False
        if f.get("pin") and r["pin"] != f["pin"]:
            return False
        if f.get("city") and f["city"].lower() not in (r["city"] or "").lower():
            return False
        if f.get("keyword") and f["keyword"].lower() != r["keyword"].lower():
            return False
        if f.get("min_price") is not None and (r["selling_price"] or 0) < f["min_price"]:
            return False
        if f.get("max_price") is not None and (r["selling_price"] or 0) > f["max_price"]:
            return False
        if f.get("min_discount") is not None and (r["discount_pct"] or 0) < f["min_discount"]:
            return False
        if f.get("max_discount") is not None and (r["discount_pct"] or 0) > f["max_discount"]:
            return False
        if f.get("stock") == "in" and not r["in_stock"]:
            return False
        if f.get("stock") == "out" and r["in_stock"]:
            return False
        return True
    return [r for r in rows if ok(r)]


def latest_session_id(db: Database, pid: int) -> Optional[int]:
    r = db.one("SELECT id FROM sessions WHERE project_id=? ORDER BY id DESC LIMIT 1", (pid,))
    return r["id"] if r else None


def kpis(db: Database, pid: int) -> dict:
    tasks = db.q("SELECT t.* FROM tasks t JOIN sessions s ON s.id=t.session_id WHERE s.project_id=?", (pid,))
    # latest status per (pin, keyword)
    latest: dict[tuple, dict] = {}
    for t in tasks:
        if t["status"] != "done" or not t["availability"]:
            continue
        k = (t["pin"], t["keyword"].lower())
        if k not in latest or t["id"] > latest[k]["id"]:
            latest[k] = dict(t)
    pins = {t["pin"] for t in tasks}
    kws = {t["keyword"].lower() for t in tasks}
    cur = latest_products(db, pid)
    unservice = {k[0] for k, v in latest.items() if v["availability"] == "Unserviceable"}
    etas = [eta_minutes(r["delivery_eta"]) for r in cur if r["in_stock"]]
    etas = [e for e in etas if e is not None]
    discounts = [r["discount_pct"] for r in cur if r["discount_pct"] is not None]
    changes = detect_changes(db, pid)
    sessions = db.one("SELECT COUNT(*) n FROM sessions WHERE project_id=? AND status IN ('completed','completed_with_errors')", (pid,))["n"]
    tasks_done = sum(1 for t in tasks if t["status"] == "done")
    return {
        "pins": len(pins), "keywords": len(kws),
        "unique_products": len({r["product_key"] for r in cur}),
        "in_stock": sum(1 for r in cur if r["in_stock"]),
        "out_of_stock": sum(1 for r in cur if not r["in_stock"]),
        "unserviceable_pins": len(unservice),
        "avg_eta": round(sum(etas) / len(etas), 1) if etas else None,
        "avg_discount": round(sum(discounts) / len(discounts), 1) if discounts else None,
        "price_changes": len({(c["product_key"], c["pin"]) for c in changes if c["price_change"] and c["verified"]}),
        "tasks_completed": tasks_done, "sessions_completed": sessions,
        "status_counts": {b: sum(1 for v in latest.values() if v["availability"] == b) for b in BUSINESS},
    }


def price_comparison(db: Database, pid: int, keyword: Optional[str] = None) -> list[dict]:
    """Same product variant (product_key) compared across PIN codes using latest observations."""
    rows = latest_products(db, pid, filters={"keyword": keyword} if keyword else None)
    groups: dict[str, list[dict]] = defaultdict(list)
    seen = set()
    for r in rows:
        if (r["product_key"], r["pin"]) in seen:
            continue
        seen.add((r["product_key"], r["pin"]))
        groups[r["product_key"]].append(r)
    out = []
    for key, obs in groups.items():
        avail = [o for o in obs if o["in_stock"] and o["selling_price"]]
        prices = [o["selling_price"] for o in avail]
        lo = min(prices) if prices else None
        hi = max(prices) if prices else None
        maxd = max((o["discount_pct"] or 0 for o in obs), default=0)
        for o in obs:
            o = dict(o)
            o["is_lowest"] = lo is not None and o["in_stock"] and o["selling_price"] == lo and hi != lo
            o["is_highest"] = hi is not None and o["in_stock"] and o["selling_price"] == hi and hi != lo
            o["is_max_discount"] = maxd > 0 and (o["discount_pct"] or 0) == maxd
            o["price_spread"] = round(hi - lo, 2) if lo is not None and hi is not None else None
            o["locations"] = len(obs)
            o["partial_availability"] = 0 < len(avail) < len(obs)
            out.append(o)
    out.sort(key=lambda x: (x["name"].lower(), x["quantity"], x["pin"]))
    return out


def detect_changes(db: Database, pid: int, session_id: Optional[int] = None, since: Optional[str] = None) -> list[dict]:
    """Compare each matched observation with the previous observation of the same product at the same PIN.

    `verified` is False when either side lacks the value needed to compare (missing price/MRP),
    so unverifiable changes are never reported as real ones.
    """
    params: list = [pid]
    where = "project_id=? AND is_match=1"
    if since:
        where += " AND observed_at>=?"
        params.append(since)
    rows = [dict(r) for r in db.q(f"SELECT * FROM products WHERE {where} ORDER BY observed_at, id", params)]
    if since:  # we still need the observation just before the window
        keys = {(r["product_key"], r["pin"]) for r in rows}
        before = [dict(r) for r in db.q("SELECT * FROM products WHERE project_id=? AND is_match=1 AND observed_at<? ORDER BY observed_at, id",
                                        (pid, since))]
        rows = [r for r in before if (r["product_key"], r["pin"]) in keys] + rows
    last: dict[tuple, dict] = {}
    changes = []
    for r in rows:
        k = (r["product_key"], r["pin"])
        prev = last.get(k)
        if prev and prev["session_id"] != r["session_id"] and (not session_id or r["session_id"] == session_id) \
                and (not since or r["observed_at"] >= since):
            c = _diff(prev, r)
            if c:
                changes.append(c)
        if not prev or prev["session_id"] != r["session_id"]:
            last[k] = r
    return changes


def _diff(prev: dict, cur: dict) -> Optional[dict]:
    p0, p1 = prev["selling_price"], cur["selling_price"]
    m0, m1 = prev["mrp"], cur["mrp"]
    d0, d1 = prev["discount_pct"], cur["discount_pct"]
    price_change = p0 is not None and p1 is not None and abs(p1 - p0) >= 0.01
    mrp_change = m0 is not None and m1 is not None and abs(m1 - m0) >= 0.01
    disc_change = d0 is not None and d1 is not None and abs(d1 - d0) >= 0.5
    stock_change = bool(prev["in_stock"]) != bool(cur["in_stock"])
    eta_change = (prev["delivery_eta"] or "") != (cur["delivery_eta"] or "") and prev["delivery_eta"] and cur["delivery_eta"]
    verified = None not in (p0, p1)
    if not (price_change or mrp_change or disc_change or stock_change or eta_change or not verified):
        return None
    pct = round((p1 - p0) / p0 * 100, 2) if price_change and p0 else None
    kinds = []
    if price_change:
        kinds.append("Price decrease" if p1 < p0 else "Price increase")
    if mrp_change:
        kinds.append("MRP change")
    if disc_change:
        kinds.append("Discount change")
    if stock_change:
        kinds.append("Back in stock" if cur["in_stock"] else "Went out of stock")
    if eta_change:
        kinds.append("Delivery time change")
    if not verified:
        kinds.append("Unverified (missing price data)")
    return {
        "product_key": cur["product_key"], "name": cur["name"], "quantity": cur["quantity"], "pin": cur["pin"],
        "city": cur["city"], "keyword": cur["keyword"], "prev_at": prev["observed_at"], "cur_at": cur["observed_at"],
        "prev_price": p0, "cur_price": p1, "prev_mrp": m0, "cur_mrp": m1, "prev_discount": d0, "cur_discount": d1,
        "prev_in_stock": bool(prev["in_stock"]), "cur_in_stock": bool(cur["in_stock"]),
        "prev_eta": prev["delivery_eta"], "cur_eta": cur["delivery_eta"], "price_change_pct": pct,
        "price_change": price_change, "verified": verified, "change": ", ".join(kinds), "session_id": cur["session_id"],
    }


def disappeared(db: Database, pid: int, session_id: int) -> list[dict]:
    """Matched products seen at a PIN/keyword in the previous successful task but absent now.
    Only reported when the current task completed successfully (otherwise it's unverifiable)."""
    out = []
    for t in db.q("SELECT * FROM tasks WHERE session_id=? AND status='done' AND serviceability='Serviceable'", (session_id,)):
        prev = db.one("SELECT t.id FROM tasks t JOIN sessions s ON s.id=t.session_id WHERE s.project_id=? AND t.pin=? "
                      "AND lower(t.keyword)=lower(?) AND t.status='done' AND t.serviceability='Serviceable' AND t.id<? "
                      "ORDER BY t.id DESC LIMIT 1", (pid, t["pin"], t["keyword"], t["id"]))
        if not prev:
            continue
        before = {r["product_key"]: dict(r) for r in db.q("SELECT * FROM products WHERE task_id=? AND is_match=1", (prev["id"],))}
        now = {r["product_key"] for r in db.q("SELECT product_key FROM products WHERE task_id=?", (t["id"],))}
        for k, r in before.items():
            if k not in now:
                out.append({**r, "change": "Disappeared from search results"})
    return out


def history_series(db: Database, pid: int, product_key: str, pin: Optional[str] = None,
                   start: Optional[str] = None, end: Optional[str] = None) -> list[dict]:
    sql = "SELECT observed_at, pin, selling_price, mrp, discount_pct, in_stock, delivery_eta FROM products WHERE project_id=? AND product_key=?"
    params: list = [pid, product_key]
    if pin:
        sql += " AND pin=?"
        params.append(pin)
    if start:
        sql += " AND observed_at>=?"
        params.append(start)
    if end:
        sql += " AND observed_at<=?"
        params.append(end)
    return [dict(r) for r in db.q(sql + " ORDER BY observed_at", params)]


def range_start(label: str) -> Optional[str]:
    hours = {"Last 24 hours": 24, "Last 7 days": 24 * 7, "Last 30 days": 24 * 30, "Last 90 days": 24 * 90}.get(label)
    if not hours:
        return None
    return (datetime.now() - timedelta(hours=hours)).replace(microsecond=0).isoformat(sep=" ")


def pin_summary(db: Database, session_id: int) -> list[dict]:
    out = []
    for pin in [r["pin"] for r in db.q("SELECT DISTINCT pin FROM tasks WHERE session_id=? ORDER BY pin", (session_id,))]:
        ts = [dict(t) for t in db.q("SELECT * FROM tasks WHERE session_id=? AND pin=?", (session_id, pin))]
        loc = db.location(pin)
        prods = db.q("SELECT * FROM products WHERE session_id=? AND pin=? AND is_match=1", (session_id, pin))
        etas = [eta_minutes(t["delivery_eta"]) for t in ts if t["delivery_eta"]]
        etas = [e for e in etas if e is not None]
        serv = db.one("SELECT status FROM serviceability_log WHERE session_id=? AND pin=? ORDER BY id DESC LIMIT 1", (session_id, pin))
        out.append({
            "pin": pin, "city": loc["city"] if loc else "", "area": loc["area"] if loc else "",
            "district": loc["district"] if loc else "", "state": loc["state"] if loc else "",
            "serviceability": serv["status"] if serv else "Not checked",
            "keywords": len(ts), **{b: sum(1 for t in ts if t["availability"] == b) for b in BUSINESS},
            "errors": sum(1 for t in ts if t["status"] == "failed"),
            "matched_products": len(prods), "in_stock_products": sum(1 for p in prods if p["in_stock"]),
            "avg_eta_min": round(sum(etas) / len(etas), 1) if etas else None,
        })
    return out


def keyword_summary(db: Database, session_id: int) -> list[dict]:
    out = []
    for kw in [r["keyword"] for r in db.q("SELECT DISTINCT keyword FROM tasks WHERE session_id=? ORDER BY keyword", (session_id,))]:
        ts = [dict(t) for t in db.q("SELECT * FROM tasks WHERE session_id=? AND keyword=?", (session_id, kw))]
        prods = [dict(p) for p in db.q("SELECT * FROM products WHERE session_id=? AND keyword=? AND is_match=1", (session_id, kw))]
        prices = [p["selling_price"] for p in prods if p["selling_price"] and p["in_stock"]]
        disc = [p["discount_pct"] for p in prods if p["discount_pct"] is not None]
        out.append({
            "keyword": kw, "pins": len(ts), **{b: sum(1 for t in ts if t["availability"] == b) for b in BUSINESS},
            "errors": sum(1 for t in ts if t["status"] == "failed"),
            "unique_products": len({p["product_key"] for p in prods}),
            "min_price": min(prices) if prices else None, "max_price": max(prices) if prices else None,
            "avg_discount": round(sum(disc) / len(disc), 1) if disc else None,
            "captured_total": sum(t["products_found"] or 0 for t in ts),
        })
    return out
