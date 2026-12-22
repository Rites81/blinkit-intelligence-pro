"""History, change detection, alerts, duplicates, Excel/CSV generation, HAR import, backups."""
import csv
import json

import pytest
from openpyxl import load_workbook

from blinkit_intel.alerts.engine import add_rule, evaluate_session
from blinkit_intel.analytics import engine as an
from blinkit_intel.db import Database
from blinkit_intel.engine.controller import ExtractionController
from blinkit_intel.integration.har_import import extract_searches, import_har
from blinkit_intel.reporting.excel import PRIMARY_COLUMNS, export_csv, generate_report

from conftest import FakeResolver, bp
from test_parser_classification import PAYLOAD


def session(db, settings, client, script, pins, kws, loc=None):
    client.script_search = script
    client.script_location = loc or {}
    pid = db.ensure_default_project()
    ctl = ExtractionController(db, settings, FakeResolver(), client_factory=client)
    sid = ctl.start(pid, kws, pins)
    ctl.wait(30)
    return pid, sid


def test_history_append_only_and_changes(db, fast_settings, fake_client):
    pid, s1 = session(db, fast_settings, fake_client, {("110001", "digital bp machine"): [bp(price=2000, mrp=2500)]},
                      ["110001"], ["digital bp machine"])
    _, s2 = session(db, fast_settings, fake_client, {("110001", "digital bp machine"): [bp(price=1700, mrp=2500, stock=False)]},
                    ["110001"], ["digital bp machine"])
    assert db.one("SELECT COUNT(*) n FROM products")["n"] == 2  # nothing overwritten
    ch = an.detect_changes(db, pid)
    assert len(ch) == 1
    c = ch[0]
    assert c["prev_price"] == 2000 and c["cur_price"] == 1700 and c["price_change_pct"] == -15.0
    assert "Price decrease" in c["change"] and "Went out of stock" in c["change"] and c["verified"]
    # latest view returns only the newest observation
    cur = an.latest_products(db, pid)
    assert len(cur) == 1 and cur[0]["selling_price"] == 1700
    series = an.history_series(db, pid, c["product_key"])
    assert [r["selling_price"] for r in series] == [2000, 1700]


def test_unverifiable_change_is_labelled(db, fast_settings, fake_client):
    pid, _ = session(db, fast_settings, fake_client, {("110001", "digital bp machine"): [bp(price=2000)]}, ["110001"], ["digital bp machine"])
    # simulate an observation whose price could not be read
    db.exec("UPDATE products SET selling_price=NULL")
    _, _ = session(db, fast_settings, fake_client, {("110001", "digital bp machine"): [bp(price=1800)]}, ["110001"], ["digital bp machine"])
    ch = an.detect_changes(db, pid)
    assert len(ch) == 1 and ch[0]["verified"] is False and "Unverified" in ch[0]["change"]


def test_alerts_fire_on_thresholds(db, fast_settings, fake_client):
    pid, _ = session(db, fast_settings, fake_client, {("110001", "digital bp machine"): [bp(price=2000, stock=False, eta="20 mins")]},
                     ["110001"], ["digital bp machine"])
    add_rule(db, pid, "price_drop_pct", 10)
    add_rule(db, pid, "price_rise_pct", 10)
    add_rule(db, pid, "back_in_stock", pin="110001")
    add_rule(db, pid, "delivery_above_min", 30)
    add_rule(db, pid, "disappeared")
    _, s2 = session(db, fast_settings, fake_client, {("110001", "digital bp machine"): [bp(price=1700, eta="35 mins")]},
                    ["110001"], ["digital bp machine"])
    msgs = [r["message"] for r in db.q("SELECT message FROM alerts WHERE session_id=?", (s2,))]
    assert any(m.startswith("Price drop 15.0%") for m in msgs)
    assert any(m.startswith("Back in stock") for m in msgs)
    assert any("Delivery 35 mins" in m for m in msgs)
    assert not any(m.startswith("Price rise") for m in msgs)
    _, s3 = session(db, fast_settings, fake_client, {("110001", "digital bp machine"): []}, ["110001"], ["digital bp machine"])
    assert any("Disappeared" in r["message"] for r in db.q("SELECT message FROM alerts WHERE session_id=?", (s3,)))


def test_duplicate_products_in_one_task_are_not_stored_twice(db, fast_settings, fake_client):
    _, sid = session(db, fast_settings, fake_client, {("110001", "digital bp machine"): [bp(), bp()]}, ["110001"], ["digital bp machine"])
    assert db.one("SELECT COUNT(*) n FROM products WHERE session_id=?", (sid,))["n"] == 1


def test_manual_match_decision_overrides(db, fast_settings, fake_client):
    pid, sid = session(db, fast_settings, fake_client, {("110001", "cervical collar"): [bp("Soft Neck Wrap", 300, 400, pid="7")]},
                       ["110001"], ["cervical collar"])
    row = db.one("SELECT * FROM products WHERE session_id=?", (sid,))
    assert row["is_match"] == 0
    db.set_decision(pid, "cervical collar", row["product_key"], "approved")
    assert db.one("SELECT is_match FROM products WHERE id=?", (row["id"],))["is_match"] == 1
    # future extractions honour the decision
    _, s2 = session(db, fast_settings, fake_client, {("110001", "cervical collar"): [bp("Soft Neck Wrap", 300, 400, pid="7")]},
                    ["110001"], ["cervical collar"])
    assert db.one("SELECT is_match FROM products WHERE session_id=?", (s2,))["is_match"] == 1


def test_excel_report_structure_and_formatting(db, fast_settings, fake_client, tmp_path):
    pid, sid = session(db, fast_settings, fake_client, {
        ("110001", "digital bp machine"): [bp(), bp("Test Blood Pressure Monitor Pro", 3000, 4000, stock=False, pid="2")],
        ("110001", "cervical collar"): [],
    }, ["110001", "400001"], ["digital bp machine", "cervical collar"],
        loc={"400001": __import__("blinkit_intel.core.models", fromlist=["x"]).Serviceability.UNSERVICEABLE})
    out = generate_report(db, pid, tmp_path / "r.xlsx", session_ids=[sid])
    wb = load_workbook(out)
    assert wb.sheetnames == ["Executive Summary", "Complete Product Data", "PIN Code Summary", "Keyword Summary",
                             "Price Comparison", "Out of Stock Products", "Unserviceable Locations",
                             "Price Change History", "Extraction Errors"]
    ws = wb["Complete Product Data"]
    assert [c.value for c in ws[1]] == PRIMARY_COLUMNS and len(PRIMARY_COLUMNS) == 13
    assert ws.freeze_panes == "A2" and ws.auto_filter.ref
    assert ws["A1"].fill.fgColor.rgb.endswith("0C831F") and ws["A1"].font.bold and ws["A1"].font.color.rgb.endswith("FFFFFF")
    statuses = sorted(r[11].value for r in ws.iter_rows(min_row=2))
    assert statuses == ["In Stock", "Out of Stock", "Product Unavailable", "Unserviceable", "Unserviceable"]
    row = next(r for r in ws.iter_rows(min_row=2) if r[11].value == "In Stock")
    assert row[0].value == "Blinkit" and row[7].value == 2198 and row[8].value == 1699
    assert row[9].value == pytest.approx(0.2270, abs=1e-4) and row[9].number_format == "0.00%"
    assert "₹" in row[7].number_format and row[12].number_format == "dd-mmm-yyyy hh:mm"
    assert len(ws.conditional_formatting) >= 1
    assert wb["Out of Stock Products"].max_row == 2


def test_csv_export(db, fast_settings, fake_client, tmp_path):
    pid, sid = session(db, fast_settings, fake_client, {("110001", "digital bp machine"): [bp("=HYPERLINK Monitor Blood Pressure Digital")]},
                       ["110001"], ["digital bp machine"])
    out = export_csv(db, pid, tmp_path / "r.csv", session_ids=[sid])
    rows = list(csv.reader(open(out, encoding="utf-8-sig")))
    assert rows[0] == PRIMARY_COLUMNS
    assert rows[1][5].startswith("'=")  # formula injection neutralised
    assert rows[1][9] == "22.70"


def test_filtered_pin_and_keyword_exports(db, fast_settings, fake_client, tmp_path):
    pid, sid = session(db, fast_settings, fake_client, {(p, k): [bp(pid=p + k)] for p in ("110001", "560001") for k in ("digital bp machine", "bp monitor")},
                       ["110001", "560001"], ["digital bp machine", "bp monitor"])
    from blinkit_intel.reporting.excel import primary_rows
    assert {r[1] for r in primary_rows(db, pid, [sid], pin="560001")} == {"560001"}
    assert {r[4] for r in primary_rows(db, pid, [sid], keyword="bp monitor")} == {"bp monitor"}
    one = db.one("SELECT id FROM products WHERE session_id=? LIMIT 1", (sid,))["id"]
    assert len(primary_rows(db, pid, [sid], product_ids={one})) == 1


def test_price_comparison_highlights(db, fast_settings, fake_client):
    pid, _ = session(db, fast_settings, fake_client, {("110001", "digital bp machine"): [bp(price=1600)],
                                                      ("560001", "digital bp machine"): [bp(price=1800)],
                                                      ("600001", "digital bp machine"): [bp(price=1500, stock=False)]},
                     ["110001", "560001", "600001"], ["digital bp machine"])
    comp = {c["pin"]: c for c in an.price_comparison(db, pid)}
    assert comp["110001"]["is_lowest"] and comp["560001"]["is_highest"]
    assert not comp["600001"]["is_lowest"]  # out-of-stock prices are not "lowest available"
    assert comp["110001"]["price_spread"] == 200 and comp["110001"]["partial_availability"]


def test_har_import(db, tmp_path):
    har = {"log": {"entries": [
        {"request": {"url": "https://blinkit.com/v1/layout/search?q=digital%20bp%20machine&search_type=type_to_search"},
         "response": {"content": {"text": json.dumps(PAYLOAD), "mimeType": "application/json"}}},
        {"request": {"url": "https://blinkit.com/v1/layout/empty_search"}, "response": {"content": {"text": "{}"}}},
    ]}}
    assert list(extract_searches(har)) == ["digital bp machine"]
    p = tmp_path / "s.har"
    p.write_text(json.dumps(har))
    pid = db.ensure_default_project()
    sid, counts = import_har(db, p, pid, "110001", FakeResolver())
    assert counts == {"digital bp machine": 3}
    assert db.session(sid)["trigger"] == "har_import"
    t = db.tasks(sid)[0]
    assert t["availability"] == "In Stock" and t["matched"] == 1


def test_backup_and_restore(db, tmp_path):
    pid = db.create_project("Healthcare Products")
    b = db.backup(tmp_path / "b.db")
    db.exec("DELETE FROM projects")
    live = tmp_path / "live.db"
    Database.restore(b, live)
    d2 = Database(live)
    assert [r["name"] for r in d2.projects()] == ["Healthcare Products"]
    d2.close()
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"not sqlite")
    with pytest.raises(Exception):
        Database.restore(bad, live)
