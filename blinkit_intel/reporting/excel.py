"""Excel & CSV Reporting Engine.

Primary sheet ("Complete Product Data") uses EXACTLY these 13 columns, in this order.
Rows: one per relevant product per (PIN, keyword) task, plus one row per task with no relevant
product so "Product Unavailable" and "Unserviceable" combinations are visible. Technical failures
go to the "Extraction Errors" sheet, never into the primary sheet.
"""
from __future__ import annotations

import csv
import re
from datetime import datetime
from pathlib import Path
from typing import Iterable, Optional

from openpyxl import Workbook
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .. import __version__
from ..analytics import engine as an
from ..db.database import Database

PRIMARY_COLUMNS = [
    "Platform Name", "PIN Code", "City Name", "Area Name", "Search Keyword", "Product Full Name",
    "Quantity / Unit", "MRP", "Discounted Price", "Discount Percentage", "Delivery Time",
    "In-Stock Status", "Timestamp",
]

GREEN = "0C831F"
DARK_GREEN = "085A15"
YELLOW = "F8CB46"
STATUS_FILLS = {"In Stock": "C6EFCE", "Out of Stock": "FFC7CE", "Product Unavailable": "FCD5B4", "Unserviceable": "D9D9D9"}
STATUS_FONTS = {"In Stock": "006100", "Out of Stock": "9C0006", "Product Unavailable": "974706", "Unserviceable": "404040"}
INR = '"₹"#,##0.00'
PCT = '0.00%'
DT = 'dd-mmm-yyyy hh:mm'


def _dt(s: Optional[str]):
    if not s:
        return None
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        return s


def _session_filter(db: Database, pid: int, session_ids: Optional[list[int]], since: Optional[str], until: Optional[str]):
    if session_ids:
        return list(session_ids)
    sql = "SELECT id FROM sessions WHERE project_id=?"
    params: list = [pid]
    if since:
        sql += " AND started_at>=?"
        params.append(since)
    if until:
        sql += " AND started_at<=?"
        params.append(until)
    return [r["id"] for r in db.q(sql, params)]


def primary_rows(db: Database, pid: int, session_ids: Optional[list[int]] = None, pin: Optional[str] = None,
                 keyword: Optional[str] = None, since: Optional[str] = None, until: Optional[str] = None,
                 product_ids: Optional[set[int]] = None) -> list[list]:
    """Rows for the 13-column sheet. product_ids restricts to selected product rows (filtered export)."""
    sids = _session_filter(db, pid, session_ids, since, until)
    if not sids:
        return []
    ph = ",".join("?" * len(sids))
    tsql = f"SELECT * FROM tasks WHERE session_id IN ({ph}) AND status='done' AND availability IS NOT NULL AND availability!=''"
    params: list = list(sids)
    if pin:
        tsql += " AND pin=?"
        params.append(pin)
    if keyword:
        tsql += " AND lower(keyword)=lower(?)"
        params.append(keyword)
    out = []
    for t in db.q(tsql + " ORDER BY session_id, pin, keyword", params):
        loc = db.location(t["pin"])
        city, area = (loc["city"], loc["area"]) if loc else ("", "")
        prods = db.q("SELECT * FROM products WHERE task_id=? AND is_match=1 ORDER BY relevance DESC, name", (t["id"],))
        if product_ids is not None:
            prods = [p for p in prods if p["id"] in product_ids]
            if not prods:
                continue
        if prods:
            for p in prods:
                out.append(["Blinkit", p["pin"], p["city"] or city, p["area"] or area, p["keyword"], p["name"],
                            p["quantity"], p["mrp"], p["selling_price"],
                            None if p["discount_pct"] is None else round(p["discount_pct"] / 100, 4),
                            p["delivery_eta"] or "", "In Stock" if p["in_stock"] else "Out of Stock", _dt(p["observed_at"])])
        else:
            out.append(["Blinkit", t["pin"], city, area, t["keyword"], "", "", None, None, None,
                        t["delivery_eta"] or "", t["availability"], _dt(t["finished_at"])])
    return out


# ------------------------------------------------------------ formatting helpers
def _style_header(ws, ncols: int, fill=GREEN):
    for c in range(1, ncols + 1):
        cell = ws.cell(row=1, column=c)
        cell.font = Font(bold=True, color="FFFFFF", name="Segoe UI", size=10)
        cell.fill = PatternFill("solid", fgColor=fill)
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.row_dimensions[1].height = 30
    ws.freeze_panes = "A2"


def _autosize(ws, max_width: int = 60):
    widths: dict[int, int] = {}
    for row in ws.iter_rows(min_row=1, max_row=min(ws.max_row, 2000)):
        for cell in row:
            v = cell.value
            if v is None:
                continue
            if isinstance(v, datetime):
                ln = 17
            elif isinstance(v, float):
                ln = len(f"{v:,.2f}") + 3
            else:
                ln = max(len(x) for x in str(v).split("\n"))
            widths[cell.column] = max(widths.get(cell.column, 0), ln)
    for col, w in widths.items():
        ws.column_dimensions[get_column_letter(col)].width = min(max_width, max(10, w + 2))


def _table(ws, headers: list[str], rows: Iterable[list], formats: Optional[dict[str, str]] = None,
           status_col: Optional[str] = None, fill=GREEN):
    ws.append(headers)
    n = 0
    for r in rows:
        ws.append(r)
        n += 1
    _style_header(ws, len(headers), fill)
    last_col = get_column_letter(len(headers))
    if n:
        ws.auto_filter.ref = f"A1:{last_col}{n + 1}"
    formats = formats or {}
    thin = Side(style="thin", color="E3E3E3")
    alt = PatternFill("solid", fgColor="F4FAF5")
    for i, row in enumerate(ws.iter_rows(min_row=2, max_row=n + 1), start=2):
        for cell in row:
            cell.border = Border(bottom=thin)
            cell.font = Font(name="Segoe UI", size=10)
            h = headers[cell.column - 1]
            if h in formats:
                cell.number_format = formats[h]
            if i % 2 == 0:
                cell.fill = alt
    if status_col and n:
        idx = headers.index(status_col) + 1
        col = get_column_letter(idx)
        rng = f"A2:{last_col}{n + 1}"
        for status, color in STATUS_FILLS.items():
            ws.conditional_formatting.add(
                f"{col}2:{col}{n + 1}",
                FormulaRule(formula=[f'${col}2="{status}"'], fill=PatternFill("solid", fgColor=color, bgColor=color),
                            font=Font(bold=True, color=STATUS_FONTS[status]), stopIfTrue=True))
        _ = rng
    _autosize(ws)
    return n


def _sheet_name(s: str) -> str:
    return re.sub(r"[\[\]\*\?/\\:]", "-", s)[:31]


# ------------------------------------------------------------ main report
def generate_report(db: Database, pid: int, out_path: str | Path, session_ids: Optional[list[int]] = None,
                    pin: Optional[str] = None, keyword: Optional[str] = None, since: Optional[str] = None,
                    until: Optional[str] = None, product_ids: Optional[set[int]] = None) -> Path:
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    sids = _session_filter(db, pid, session_ids, since, until)
    proj = db.project(pid)
    rows = primary_rows(db, pid, sids, pin, keyword, product_ids=product_ids)
    wb = Workbook()

    # Sheet 1: Executive Summary -----------------------------------------
    ws = wb.active
    ws.title = "Executive Summary"
    counts = {s: sum(1 for r in rows if r[11] == s) for s in STATUS_FILLS}
    in_stock = [r for r in rows if r[11] == "In Stock"]
    discounts = [r[9] for r in rows if r[9] is not None]
    prices = [r[8] for r in in_stock if r[8]]
    sess_rows = [db.session(s) for s in sids]
    errors = db.q(f"SELECT COUNT(*) n FROM errors WHERE session_id IN ({','.join('?' * len(sids))})", sids)[0]["n"] if sids else 0
    ws["A1"] = "Blinkit Intelligence Pro — Executive Summary"
    ws["A1"].font = Font(bold=True, size=16, color=DARK_GREEN, name="Segoe UI")
    ws.merge_cells("A1:D1")
    ws["A2"] = f"Project: {proj['name'] if proj else pid}    Generated: {datetime.now():%d %b %Y %H:%M}    App v{__version__}"
    ws["A2"].font = Font(italic=True, color="666666", name="Segoe UI")
    sources = sorted({s["trigger"] for s in sess_rows if s})
    kv = [
        ("Sessions included", len(sids)),
        ("Data sources", ", ".join({"manual": "Live extraction", "schedule": "Scheduled live extraction",
                                     "har_import": "User HAR import"}.get(x, x) for x in sources) or "-"),
        ("PIN codes", len({r[1] for r in rows})),
        ("Search keywords", len({r[4].lower() for r in rows})),
        ("Relevant product observations", sum(1 for r in rows if r[5])),
        ("Unique products", len({(r[5], r[6]) for r in rows if r[5]})),
        ("In Stock rows", counts["In Stock"]),
        ("Out of Stock rows", counts["Out of Stock"]),
        ("Product Unavailable (PIN x keyword)", counts["Product Unavailable"]),
        ("Unserviceable (PIN x keyword)", counts["Unserviceable"]),
        ("Average discount", (sum(discounts) / len(discounts)) if discounts else None),
        ("Lowest in-stock price", min(prices) if prices else None),
        ("Highest in-stock price", max(prices) if prices else None),
        ("Extraction errors logged", errors),
    ]
    ws.append([])
    ws.append(["Metric", "Value"])
    hdr = ws.max_row
    for k, v in kv:
        ws.append([k, v])
    for c in ("A", "B"):
        cell = ws[f"{c}{hdr}"]
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor=GREEN)
    for r in range(hdr + 1, ws.max_row + 1):
        label = ws[f"A{r}"].value
        if label == "Average discount":
            ws[f"B{r}"].number_format = PCT
        elif label and "price" in label:
            ws[f"B{r}"].number_format = INR
        ws[f"A{r}"].font = Font(bold=True, name="Segoe UI")
    ws.append([])
    ws.append(["Status legend"])
    ws[f"A{ws.max_row}"].font = Font(bold=True)
    for s, color in STATUS_FILLS.items():
        ws.append([s])
        ws[f"A{ws.max_row}"].fill = PatternFill("solid", fgColor=color)
        ws[f"A{ws.max_row}"].font = Font(bold=True, color=STATUS_FONTS[s])
    ws.append([])
    ws.append(["Notes"])
    ws[f"A{ws.max_row}"].font = Font(bold=True)
    for note in ["Discount Percentage = ((MRP - Discounted Price) / MRP) x 100; blank when MRP or price is missing.",
                 "Only products judged relevant to the search keyword (or approved by the user) are listed.",
                 "Technical failures are excluded from business statuses and listed under 'Extraction Errors'."]:
        ws.append([note])
    ws.column_dimensions["A"].width = 42
    ws.column_dimensions["B"].width = 34

    # Sheet 2: Complete Product Data (13 columns) -------------------------
    ws = wb.create_sheet("Complete Product Data")
    _table(ws, PRIMARY_COLUMNS, rows, {"MRP": INR, "Discounted Price": INR, "Discount Percentage": PCT, "Timestamp": DT},
           status_col="In-Stock Status")

    # Sheet 3: PIN Code Summary --------------------------------------------
    ws = wb.create_sheet("PIN Code Summary")
    ps = [p for s in sids for p in an.pin_summary(db, s) if (not pin or p["pin"] == pin)]
    _table(ws, ["Session", "PIN Code", "City", "Area", "District", "State", "Blinkit Serviceability", "Keywords",
                "In Stock", "Out of Stock", "Product Unavailable", "Unserviceable", "Errors", "Relevant Products",
                "In-Stock Products", "Avg Delivery (min)"],
           [[s, p["pin"], p["city"], p["area"], p["district"], p["state"], p["serviceability"], p["keywords"],
             p["In Stock"], p["Out of Stock"], p["Product Unavailable"], p["Unserviceable"], p["errors"],
             p["matched_products"], p["in_stock_products"], p["avg_eta_min"]]
            for s in sids for p in an.pin_summary(db, s) if (not pin or p["pin"] == pin)], status_col=None)
    _ = ps

    # Sheet 4: Keyword Summary ----------------------------------------------
    ws = wb.create_sheet("Keyword Summary")
    _table(ws, ["Session", "Search Keyword", "PIN Codes", "In Stock", "Out of Stock", "Product Unavailable",
                "Unserviceable", "Errors", "Unique Relevant Products", "Products Captured (all)", "Min Price",
                "Max Price", "Avg Discount %"],
           [[s, k["keyword"], k["pins"], k["In Stock"], k["Out of Stock"], k["Product Unavailable"], k["Unserviceable"],
             k["errors"], k["unique_products"], k["captured_total"], k["min_price"], k["max_price"], k["avg_discount"]]
            for s in sids for k in an.keyword_summary(db, s) if (not keyword or k["keyword"].lower() == keyword.lower())],
           {"Min Price": INR, "Max Price": INR})

    # Sheet 5: Price Comparison --------------------------------------------
    ws = wb.create_sheet("Price Comparison")
    comp = an.price_comparison(db, pid, keyword)
    if pin:
        comp = [c for c in comp if c["pin"] == pin]
    _table(ws, ["Product Name", "Variant", "PIN Code", "City", "Area", "MRP", "Selling Price", "Discount %",
                "Availability", "Delivery Time", "Lowest", "Highest", "Max Discount", "Price Spread", "Locations",
                "Available in Some Locations Only", "Last Checked"],
           [[c["name"], c["quantity"], c["pin"], c["city"], c["area"], c["mrp"], c["selling_price"],
             None if c["discount_pct"] is None else c["discount_pct"] / 100,
             "In Stock" if c["in_stock"] else "Out of Stock", c["delivery_eta"],
             "LOWEST" if c["is_lowest"] else "", "HIGHEST" if c["is_highest"] else "",
             "MAX" if c["is_max_discount"] else "", c["price_spread"], c["locations"],
             "Yes" if c["partial_availability"] else "No", _dt(c["observed_at"])] for c in comp],
           {"MRP": INR, "Selling Price": INR, "Discount %": PCT, "Price Spread": INR, "Last Checked": DT},
           status_col="Availability")
    n = ws.max_row
    if n > 1:
        ws.conditional_formatting.add(f"K2:K{n}", FormulaRule(formula=['$K2="LOWEST"'], fill=PatternFill("solid", bgColor="C6EFCE"), font=Font(bold=True, color="006100")))
        ws.conditional_formatting.add(f"L2:L{n}", FormulaRule(formula=['$L2="HIGHEST"'], fill=PatternFill("solid", bgColor="FFC7CE"), font=Font(bold=True, color="9C0006")))
        ws.conditional_formatting.add(f"M2:M{n}", FormulaRule(formula=['$M2="MAX"'], fill=PatternFill("solid", bgColor=YELLOW), font=Font(bold=True)))

    # Sheet 6: Out of Stock Products ---------------------------------------
    ws = wb.create_sheet("Out of Stock Products")
    _table(ws, PRIMARY_COLUMNS, [r for r in rows if r[11] == "Out of Stock"],
           {"MRP": INR, "Discounted Price": INR, "Discount Percentage": PCT, "Timestamp": DT}, status_col="In-Stock Status")

    # Sheet 7: Unserviceable Locations -------------------------------------
    ws = wb.create_sheet("Unserviceable Locations")
    ph = ",".join("?" * len(sids)) if sids else "NULL"
    un = db.q(f"SELECT session_id, pin, status, detail, checked_at FROM serviceability_log WHERE session_id IN ({ph}) "
              f"AND status!='Serviceable' ORDER BY pin", sids) if sids else []
    _table(ws, ["Session", "PIN Code", "City", "District", "State", "Classification", "Detail", "Checked At"],
           [[u["session_id"], u["pin"], *(lambda l: [l["city"], l["district"], l["state"]] if l else ["", "", ""])(db.location(u["pin"])),
             u["status"], u["detail"], _dt(u["checked_at"])] for u in un if not pin or u["pin"] == pin],
           {"Checked At": DT}, status_col="Classification")

    # Sheet 8: Price Change History ----------------------------------------
    ws = wb.create_sheet("Price Change History")
    ch = an.detect_changes(db, pid, since=since)
    ch = [c for c in ch if (not pin or c["pin"] == pin) and (not keyword or c["keyword"].lower() == keyword.lower())]
    _table(ws, ["Product Name", "Variant", "PIN Code", "City", "Search Keyword", "Previous Check", "Current Check",
                "Previous Price", "Current Price", "Price Change %", "Previous MRP", "Current MRP", "Previous Discount %",
                "Current Discount %", "Previous Stock", "Current Stock", "Previous Delivery", "Current Delivery",
                "Change", "Verified"],
           [[c["name"], c["quantity"], c["pin"], c["city"], c["keyword"], _dt(c["prev_at"]), _dt(c["cur_at"]),
             c["prev_price"], c["cur_price"], None if c["price_change_pct"] is None else c["price_change_pct"] / 100,
             c["prev_mrp"], c["cur_mrp"], c["prev_discount"], c["cur_discount"],
             "In Stock" if c["prev_in_stock"] else "Out of Stock", "In Stock" if c["cur_in_stock"] else "Out of Stock",
             c["prev_eta"], c["cur_eta"], c["change"], "Observed" if c["verified"] else "Not verifiable (missing data)"]
            for c in ch],
           {"Previous Price": INR, "Current Price": INR, "Previous MRP": INR, "Current MRP": INR,
            "Price Change %": PCT, "Previous Check": DT, "Current Check": DT})
    n = ws.max_row
    if n > 1:
        ws.conditional_formatting.add(f"J2:J{n}", FormulaRule(formula=["AND(ISNUMBER($J2),$J2<0)"], font=Font(bold=True, color="006100")))
        ws.conditional_formatting.add(f"J2:J{n}", FormulaRule(formula=["AND(ISNUMBER($J2),$J2>0)"], font=Font(bold=True, color="9C0006")))
        ws.conditional_formatting.add(f"T2:T{n}", FormulaRule(formula=['$T2<>"Observed"'], fill=PatternFill("solid", bgColor="FFF2CC")))

    # Sheet 9: Extraction Errors -------------------------------------------
    ws = wb.create_sheet("Extraction Errors")
    errs = db.q(f"SELECT * FROM errors WHERE session_id IN ({ph}) ORDER BY id", sids) if sids else []
    _table(ws, ["Session", "PIN Code", "Search Keyword", "Technical State", "Message", "Time"],
           [[e["session_id"], e["pin"], e["keyword"], e["kind"], e["message"], _dt(e["at"])] for e in errs
            if (not pin or e["pin"] == pin)], {"Time": DT}, fill="7F7F7F")

    wb.active = 1  # open on the primary data sheet
    tmp = out_path.with_suffix(".tmp.xlsx")
    wb.save(tmp)
    tmp.replace(out_path)
    return out_path


def export_csv(db: Database, pid: int, out_path: str | Path, **kw) -> Path:
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    rows = primary_rows(db, pid, **kw)
    with open(out_path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(PRIMARY_COLUMNS)
        for r in rows:
            r = list(r)
            r[9] = "" if r[9] is None else f"{r[9] * 100:.2f}"
            r[12] = r[12].strftime("%Y-%m-%d %H:%M:%S") if isinstance(r[12], datetime) else (r[12] or "")
            # neutralise spreadsheet formula injection in text fields
            r = [("'" + v) if isinstance(v, str) and v[:1] in ("=", "+", "-", "@") else ("" if v is None else v) for v in r]
            w.writerow(r)
    return out_path


def safe_filename(name: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    return name or "report"
