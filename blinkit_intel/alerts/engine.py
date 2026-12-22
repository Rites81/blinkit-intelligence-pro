"""Smart Alert engine: evaluates user rules against the changes observed in a session."""
from __future__ import annotations

from ..analytics.engine import detect_changes, disappeared
from ..db.database import Database, now_iso
from ..integration.parser import eta_minutes

RULE_KINDS = {
    "price_drop_pct": "Price decreases by more than X %",
    "price_rise_pct": "Price increases by more than X %",
    "discount_change_pts": "Discount changes by more than X percentage points",
    "back_in_stock": "Product becomes available",
    "out_of_stock": "Product goes out of stock",
    "delivery_above_min": "Delivery time rises above X minutes",
    "delivery_change": "Delivery time changes",
    "disappeared": "Product disappears from search results",
}


def add_rule(db: Database, project_id: int, kind: str, threshold: float | None = None, pin: str = "",
             keyword: str = "", product_key: str = "") -> int:
    if kind not in RULE_KINDS:
        raise ValueError(f"Unknown alert type {kind}")
    return db.exec("INSERT INTO alert_rules(project_id, kind, threshold, pin, keyword, product_key, created_at) VALUES(?,?,?,?,?,?,?)",
                   (project_id, kind, threshold, pin.strip(), keyword.strip(), product_key, now_iso()))


def _applies(rule, c) -> bool:
    if rule["pin"] and rule["pin"] != c["pin"]:
        return False
    if rule["keyword"] and rule["keyword"].lower() != c["keyword"].lower():
        return False
    if rule["product_key"] and rule["product_key"] != c["product_key"]:
        return False
    return True


def evaluate_session(db: Database, session_id: int) -> list[str]:
    sess = db.session(session_id)
    if not sess:
        return []
    pid = sess["project_id"]
    rules = db.q("SELECT * FROM alert_rules WHERE project_id=? AND enabled=1", (pid,))
    if not rules:
        return []
    changes = [c for c in detect_changes(db, pid, session_id=session_id) if c["verified"]]
    current = [dict(r) for r in db.q("SELECT * FROM products WHERE session_id=? AND is_match=1", (session_id,))]
    gone = disappeared(db, pid, session_id) if any(r["kind"] == "disappeared" for r in rules) else []
    fired: list[str] = []
    for rule in rules:
        k, th = rule["kind"], rule["threshold"]
        for c in changes:
            if not _applies(rule, c):
                continue
            where = f"{c['name']} ({c['quantity']}) @ {c['pin']}"
            msg = None
            pct = c["price_change_pct"]
            if k == "price_drop_pct" and pct is not None and pct < 0 and abs(pct) >= (th or 0):
                msg = f"Price drop {abs(pct):.1f}%: {where} ₹{c['prev_price']:g} → ₹{c['cur_price']:g}"
            elif k == "price_rise_pct" and pct is not None and pct > 0 and pct >= (th or 0):
                msg = f"Price rise {pct:.1f}%: {where} ₹{c['prev_price']:g} → ₹{c['cur_price']:g}"
            elif k == "discount_change_pts" and c["prev_discount"] is not None and c["cur_discount"] is not None \
                    and abs(c["cur_discount"] - c["prev_discount"]) >= (th or 0.5):
                msg = f"Discount {c['prev_discount']:g}% → {c['cur_discount']:g}%: {where}"
            elif k == "back_in_stock" and c["cur_in_stock"] and not c["prev_in_stock"]:
                msg = f"Back in stock: {where}"
            elif k == "out_of_stock" and c["prev_in_stock"] and not c["cur_in_stock"]:
                msg = f"Went out of stock: {where}"
            elif k == "delivery_change" and c["prev_eta"] and c["cur_eta"] and c["prev_eta"] != c["cur_eta"]:
                msg = f"Delivery time {c['prev_eta']} → {c['cur_eta']}: {where}"
            if msg:
                fired.append(msg)
                db.exec("INSERT INTO alerts(rule_id, project_id, session_id, message, created_at) VALUES(?,?,?,?,?)",
                        (rule["id"], pid, session_id, msg, now_iso()))
        if k == "delivery_above_min":
            for r in current:
                if not _applies(rule, r) or not r["in_stock"]:
                    continue
                m = eta_minutes(r["delivery_eta"])
                if m is not None and m > (th or 30):
                    msg = f"Delivery {r['delivery_eta']} (> {th:g} min): {r['name']} @ {r['pin']}"
                    fired.append(msg)
                    db.exec("INSERT INTO alerts(rule_id, project_id, session_id, message, created_at) VALUES(?,?,?,?,?)",
                            (rule["id"], pid, session_id, msg, now_iso()))
        if k == "disappeared":
            for r in gone:
                if _applies(rule, r):
                    msg = f"Disappeared from results: {r['name']} @ {r['pin']} ('{r['keyword']}')"
                    fired.append(msg)
                    db.exec("INSERT INTO alerts(rule_id, project_id, session_id, message, created_at) VALUES(?,?,?,?,?)",
                            (rule["id"], pid, session_id, msg, now_iso()))
    return fired
