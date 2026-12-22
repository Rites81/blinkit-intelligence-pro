import csv
import json
import time

import pytest
from openpyxl import load_workbook

from blinkit_app.db import DB
from blinkit_app.models import *
from blinkit_app.relevance import judge
from blinkit_app.reporting import comparison, save_csv, save_workbook
from blinkit_app.service import import_har, parse_negatives, read_column


def item(pid="1", price=100.0, mrp=125.0, stock=True, eta=10, match=True, name="Amul Milk"):
    return {"id": pid, "name": name, "unit": "1 L", "brand": "Amul", "mrp": mrp, "price": price, "discount": discount_fraction(mrp, price),
            "delivery": f"{eta} MINS" if stock else OUT_OF_STOCK, "eta": eta if stock else None, "in_stock": stock, "sponsored": False,
            "image": "", "score": 100, "reason": "", "match": match}


@pytest.fixture
def db(tmp_path):
    d = DB(tmp_path / "t.db")
    s1 = d.new_session(1, ["110001", "560001", "799250"], ["milk"])
    d.save_task(s1, "110001", "milk", IN_STOCK, "Delhi", "CP", [item(), item("2", match=False, name="Milk Bread")])
    d.save_task(s1, "560001", "milk", IN_STOCK, "Blr", "MG", [item(price=110.0)])
    d.save_task(s1, "799250", "milk", UNSERVICEABLE, "Dhm", "X", [])
    d.end_session(s1, "Completed")
    s2 = d.new_session(1, ["110001", "560001"], ["milk"])
    d.save_task(s2, "110001", "milk", IN_STOCK, "Delhi", "CP", [item(price=80.0, eta=25)])
    d.save_task(s2, "560001", "milk", OUT_OF_STOCK, "Blr", "MG", [item(price=110.0, stock=False)])
    d.end_session(s2, "Completed")
    yield d
    d.c.close()


def test_changes_and_alerts(db):
    kinds = {c["pin"]: c["kinds"] for c in db.changes(1)}
    assert kinds == {"110001": ["Price decrease", "Delivery change"], "560001": ["Went out of stock"]}
    db.x("INSERT INTO rules(kind,threshold) VALUES('slow',20)")
    msgs = db.evaluate_alerts(2)
    assert len(msgs) == 3 and any("-20.0%" in m for m in msgs) and any("25 min" in m for m in msgs)
    db.x("UPDATE rules SET pin='400001'")
    assert db.evaluate_alerts(2) == []


def test_decisions_apply_to_stored_and_future(db):
    db.decide("Milk", "1", False)
    assert db.one("SELECT status FROM tasks WHERE session_id=2 AND pin='110001'")["status"] == UNAVAILABLE
    assert db.one("SELECT status FROM tasks WHERE pin='799250'")["status"] == UNSERVICEABLE
    db.decide("milk", "1", True)
    assert db.one("SELECT status FROM tasks WHERE session_id=2 AND pin='110001'")["status"] == IN_STOCK
    assert db.decisions() == {("milk", "1"): True}


def test_crash_recovery_and_resume(tmp_path):
    d = DB(tmp_path / "c.db")
    s = d.new_session(1, ["110001"], ["a", "b", "c"])
    d.save_task(s, "110001", "a", UNAVAILABLE, "", "", [])
    d.save_task(s, "110001", "b", IN_STOCK, "", "", [item()], partial=True)
    d.c.close()
    d = DB(tmp_path / "c.db")
    assert d.one("SELECT state FROM sessions")["state"] == "Interrupted" and d.open_tasks(s) == [("110001", "b"), ("110001", "c")]
    d.save_task(s, "110001", "b", IN_STOCK, "", "", [item()])
    assert d.one("SELECT COUNT(*) n FROM products")["n"] == 1
    d.c.close()


def test_workbook_and_csv(db, tmp_path):
    p = save_workbook(db, tmp_path / "r.xlsx", 1)
    wb = load_workbook(p)
    assert len(wb.sheetnames) == 9 + 1 - 1 and [c.value for c in wb["Blinkit Data"][1]] == COLUMNS
    assert {r[11].value for r in wb["Blinkit Data"].iter_rows(min_row=2)} == {IN_STOCK, OUT_OF_STOCK, UNSERVICEABLE}
    assert wb["Price Change History"].max_row == 3 and wb["Unserviceable Locations"].max_row == 2 and wb["Out of Stock Products"].max_row == 2
    one = load_workbook(save_workbook(db, tmp_path / "s.xlsx", 1, session=2, pin="110001"))["Blinkit Data"]
    assert one.max_row == 2 and one["I2"].value == 80
    rows = db.rows(project=1)
    rows[0]["name"] = "=cmd()"
    out = list(csv.reader(open(save_csv(rows, tmp_path / "r.csv"), encoding="utf-8-sig")))
    assert out[0] == COLUMNS and out[1][5] == "'=cmd()"


def test_comparison(db):
    g = comparison(db.rows(project=1, session=1))
    assert len(g) == 1 and (g[0]["lowest"], g[0]["highest"], g[0]["spread"]) == (100, 110, 10) and not g[0]["partial"]
    assert comparison(db.rows(project=1, session=2))[0]["partial"]


def test_schedule_and_backup(db, tmp_path):
    db.x("INSERT INTO schedules(project_id,minutes,next_run) VALUES(1,60,?)", time.time() - 9999)
    s = db.due()
    db.ran(s)
    assert db.due() is None and db.one("SELECT next_run n FROM schedules")["n"] > time.time() + 3500
    db.backup(tmp_path / "b.db")
    db.x("DELETE FROM tasks")
    db.restore(tmp_path / "b.db")
    assert db.one("SELECT COUNT(*) n FROM tasks")["n"] == 5
    (tmp_path / "bad.db").write_text("nope" * 500)
    with pytest.raises(ValueError):
        db.restore(tmp_path / "bad.db")


def test_negatives():
    n = parse_negatives("organic\nMilk: camel, goat milk")
    assert n == {"*": ("organic",), "milk": ("camel", "goat milk")}
    assert judge("milk", "Aadvik Camel Milk", negatives=n["milk"])[0] == 0 and judge("milk", "Amul Milk", negatives=n["milk"])[0] == 100


def test_har_and_files(db, tmp_path):
    sn = {"widget_type": "product_card_snippet_type_2", "data": {"product_id": "9", "name": {"text": "Amul Cow Milk"}, "variant": {"text": "1 L"},
          "normal_price": {"text": "₹1,050"}, "mrp": {"text": "₹1,400"}, "inventory": 3}}
    har = {"log": {"entries": [{"request": {"url": "https://blinkit.com/v1/layout/search?q=milk"},
                                "response": {"content": {"text": json.dumps({"response": {"snippets": [sn]}})}}}]}}
    (tmp_path / "x.har").write_text(json.dumps(har), encoding="utf8")
    sid, n = import_har(db, 1, tmp_path / "x.har", "110001")
    r = db.rows(session=sid)[0]
    assert n == 1 and (r["price"], r["mrp"], r["discount"]) == (1050, 1400, .25)
    (tmp_path / "y.har").write_text('{"log":{"entries":[]}}')
    with pytest.raises(ValueError):
        import_har(db, 1, tmp_path / "y.har", "110001")
    (tmp_path / "k.csv").write_text("Keyword,Group\nmilk,Grocery\nbread,Grocery\n")
    assert read_column(tmp_path / "k.csv") == ["milk", "bread"]
