"""Reports built from the database: a 9-sheet workbook and a 13-column CSV."""
from __future__ import annotations

import csv
import os
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .export import HEAD_FILL, HEAD_FONT, LINE, RUPEE, STATUS_STYLE
from .models import COLUMNS, IN_STOCK, OUT_OF_STOCK, STATUSES, UNAVAILABLE, UNSERVICEABLE

PCT = "0.0%"
PLACEHOLDER = {UNSERVICEABLE: "Not serviceable: Blinkit does not deliver to this PIN code"}
BAND = PatternFill("solid", fgColor="F5F8FC")
BODY = Font(name="Calibri", size=11)
FILLS = {s: (PatternFill("solid", fgColor=bg), Font(name="Calibri", size=11, bold=True, color=fg)) for s, (bg, fg) in STATUS_STYLE.items()}


def standard_row(r: dict) -> list:
    """One database row in the 13-column order."""
    head = ["Blinkit", int(r["pin"]), r["city"], r["area"], r["keyword"]]
    if r["name"] is None:
        st = r["task_status"]
        return head + [PLACEHOLDER.get(st, f'No matching product found for "{r["keyword"]}"'), "N/A", None, None, None,
                       "Not serviceable" if st == UNSERVICEABLE else "N/A", st, r["checked"]]
    return head + [r["name"], r["unit"] or "N/A", r["mrp"], r["price"], r["discount"], r["delivery"],
                   IN_STOCK if r["in_stock"] else OUT_OF_STOCK, r["checked"]]


def _save(path: Path, write) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("~" + path.stem + ".tmp")
    write(tmp)
    try:
        os.replace(tmp, path)
    except PermissionError:  # open in Excel: save beside it
        path = path.with_name(f"{path.stem}_{datetime.now():%H%M%S}{path.suffix}")
        os.replace(tmp, path)
    return path


def save_csv(rows: list[dict], path: Path) -> Path:
    def safe(v):  # spreadsheet apps run cells that start with these characters
        return "'" + v if isinstance(v, str) and v[:1] in "=+-@\t\r" and v else "" if v is None else v

    def write(tmp):
        with open(tmp, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(COLUMNS)
            for r in rows:
                row = standard_row(r)
                row[9] = None if row[9] is None else f"{row[9] * 100:.1f}%"
                w.writerow([safe(v) for v in row])
    return _save(path, write)


def _sheet(wb, title, heads, rows, formats=None, status=None):
    ws = wb.create_sheet(title)
    ws.append(heads)
    for c in ws[1]:
        c.fill, c.font, c.border = HEAD_FILL, HEAD_FONT, LINE
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.row_dimensions[1].height = 32
    ws.freeze_panes = "A2"
    formats, looks = formats or {}, {}
    widths = [len(h) + 5 for h in heads]
    for n, row in enumerate(rows, 2):
        for col, val in enumerate(row, 1):
            if isinstance(val, str):
                val = ILLEGAL_CHARACTERS_RE.sub("", val)
            f = formats.get(col)
            c = ws.cell(n, col, val)
            if isinstance(val, str):
                c.data_type = "s"  # never a formula
            mark = val if status and col in status and val in FILLS else None
            key = (n % 2, f, mark)
            if key in looks:  # reusing a finished style is several times faster than setting each part
                c._style = looks[key]
            else:
                c.font, c.border, c.alignment = BODY, LINE, Alignment(vertical="center")
                if n % 2:
                    c.fill = BAND
                if f:
                    c.number_format = f
                if mark:
                    c.fill, c.font = FILLS[mark]
                    c.alignment = Alignment(horizontal="center", vertical="center")
                looks[key] = c._style
            shown = "" if val is None else f"₹{val:,.2f}" if f == RUPEE else f"{val:.1%}" if f == PCT else str(val)
            widths[col - 1] = max(widths[col - 1], len(shown) + 3)
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = min(w * 1.05, 90)
    ws.auto_filter.ref = f"A1:{get_column_letter(len(heads))}{max(ws.max_row, 1)}"
    return ws


STD_FMT = {2: "0", 8: RUPEE, 9: RUPEE, 10: PCT}


def comparison(rows: list[dict]) -> list[dict]:
    """Group the same product across PIN codes, with the lowest and highest available price."""
    groups = defaultdict(dict)
    for r in rows:
        if r["name"] is not None:
            groups[r["product_id"]].setdefault(r["pin"], r)  # rows arrive newest first
    served = defaultdict(set)  # keyword -> PIN codes where it was checked and Blinkit delivers
    for r in rows:
        if r["task_status"] != UNSERVICEABLE:
            served[r["keyword"]].add(r["pin"])
    out = []
    for pid, by in groups.items():
        live = [r["price"] for r in by.values() if r["in_stock"] and r["price"]]
        lo, hi = (min(live), max(live)) if live else (None, None)
        first = next(iter(by.values()))
        pins = set().union(*(served[r["keyword"]] for r in by.values()))
        out.append({"product_id": pid, "name": first["name"], "unit": first["unit"], "brand": first["brand"], "rows": list(by.values()),
                    "lowest": lo, "highest": hi, "spread": hi - lo if live else None,
                    "max_discount": max((r["discount"] or 0 for r in by.values()), default=0),
                    "available": len(live), "partial": 0 < len(live) < len(pins)})
    return sorted(out, key=lambda g: (-(g["spread"] or 0), -len(g["rows"]), g["name"]))


def save_workbook(db, path: Path, project: int, rows: list[dict] | None = None, **scope) -> Path:
    """`rows` overrides the product rows (for filtered exports); `scope` selects sessions, dates, PIN or keyword."""
    scope = {k: v for k, v in scope.items() if v not in (None, "")}
    filtered = rows is not None
    rows = db.rows(project=project, **scope) if rows is None else rows
    products = [r for r in rows if r["name"] is not None]
    w, v = db.scope(project=project, **scope)
    tasks = db.q(f"SELECT t.*,s.source FROM tasks t JOIN sessions s ON s.id=t.session_id WHERE {w} ORDER BY t.id", *v)
    if filtered:
        keep = {r["task_id"] for r in rows}
        tasks = [t for t in tasks if t["id"] in keep]
    changes = [] if filtered else db.changes(project, **scope)
    wb = Workbook()
    wb.remove(wb.active)
    std = [standard_row(r) for r in rows]
    ws = _sheet(wb, "Blinkit Data", COLUMNS, std, STD_FMT, {12})
    ws.page_setup.orientation, ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = "landscape", 1, 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_title_rows = "1:1"

    by_status = Counter(t["status"] for t in tasks if t["state"] in ("done", "partial"))
    etas = [r["eta"] for r in products if r["in_stock"] and r["eta"]]
    discs = [r["discount"] for r in products if r["discount"] is not None]
    name = db.one("SELECT name FROM projects WHERE id=?", project)["name"]
    _sheet(wb, "Executive Summary", ["Metric", "Value"], [
        ["Project", name], ["Generated", datetime.now().astimezone().isoformat(timespec="seconds")],
        ["Runs included", len({t["session_id"] for t in tasks})], ["Data sources", ", ".join(sorted({t["source"] for t in tasks})) or "None"],
        ["PIN codes", len({t["pin"] for t in tasks})], ["Search keywords", len({t["keyword"] for t in tasks})],
        ["Product rows", len(products)], ["Unique products", len({r["product_id"] for r in products})],
        ["In Stock product rows", sum(bool(r["in_stock"]) for r in products)], ["Out of Stock product rows", sum(not r["in_stock"] for r in products)],
        *[[f"{s} (PIN × keyword checks)", by_status[s]] for s in STATUSES],
        ["Average delivery (minutes)", round(sum(etas) / len(etas), 1) if etas else None],
        ["Average discount", f"{sum(discs) / len(discs):.1%}" if discs else None],
        ["Changes since the previous check", len(changes)], ["Failed checks", sum(t["state"] == "failed" for t in tasks)]])

    def group(key):
        g = defaultdict(list)
        for t in tasks:
            g[(t["session_id"], t[key])].append(t)
        prods = defaultdict(list)
        for r in products:
            prods[(r["session_id"], r[key])].append(r)
        for k, ts in g.items():
            c = Counter(t["status"] for t in ts if t["state"] in ("done", "partial"))
            yield k, ts, [c[s] for s in STATUSES] + [sum(t["state"] == "failed" for t in ts)], prods[k]

    pin_rows = []
    for (sid, pin), ts, counts, ps in group("pin"):
        t = next((t for t in ts if t["city"]), ts[0])
        e = [p["eta"] for p in ps if p["in_stock"] and p["eta"]]
        served = "Failed" if not any(t["status"] for t in ts) else UNSERVICEABLE if counts[3] else "Serviceable"
        pin_rows.append([sid, int(pin), t["city"], t["area"], served, len(ts), *counts, len(ps), sum(bool(p["in_stock"]) for p in ps),
                         round(sum(e) / len(e), 1) if e else None])
    _sheet(wb, "PIN Code Summary", ["Run", "PIN Code", "City", "Area", "Serviceability", "Keywords", *STATUSES, "Failed", "Products",
                                    "In-Stock Products", "Avg Delivery (min)"], pin_rows, {2: "0"})
    kw_rows = []
    for (sid, kw), ts, counts, ps in group("keyword"):
        pr = [p["price"] for p in ps if p["price"]]
        ds = [p["discount"] for p in ps if p["discount"] is not None]
        kw_rows.append([sid, kw, len(ts), *counts, len({p["product_id"] for p in ps}), min(pr, default=None), max(pr, default=None),
                        sum(ds) / len(ds) if ds else None])
    _sheet(wb, "Keyword Summary", ["Run", "Search Keyword", "PIN Codes", *STATUSES, "Failed", "Unique Products", "Min Price", "Max Price",
                                   "Avg Discount"], kw_rows, {10: RUPEE, 11: RUPEE, 12: PCT})
    cmp_rows = []
    for g in comparison(rows):
        for r in g["rows"]:
            live = r["in_stock"] and g["spread"]
            cmp_rows.append([g["name"], g["unit"], int(r["pin"]), r["city"], r["area"], r["mrp"], r["price"], r["discount"],
                             IN_STOCK if r["in_stock"] else OUT_OF_STOCK, r["delivery"],
                             "Lowest" if live and r["price"] == g["lowest"] else "Highest" if live and r["price"] == g["highest"] else "",
                             g["spread"], len(g["rows"]), "Yes" if g["partial"] else "No", r["checked"]])
    _sheet(wb, "Price Comparison", ["Product Name", "Variant", "PIN Code", "City", "Area", "MRP", "Selling Price", "Discount", "Availability",
                                    "Delivery Time", "Price Position", "Price Spread", "PIN Codes Listed", "Only in Some Locations", "Checked"],
           cmp_rows, {3: "0", 6: RUPEE, 7: RUPEE, 8: PCT, 12: RUPEE}, {9})
    _sheet(wb, "Out of Stock Products", COLUMNS, [x for x in std if x[11] == OUT_OF_STOCK], STD_FMT, {12})
    unserv = {(t["session_id"], t["pin"]): t for t in tasks if t["status"] == UNSERVICEABLE}
    notes = {r["pin"]: r["note"] for r in db.q("SELECT pin,note FROM locations")}
    _sheet(wb, "Unserviceable Locations", ["Run", "PIN Code", "City", "Area", "Detail", "Checked"],
           [[s, int(p), t["city"], t["area"], notes.get(p, ""), t["checked"]] for (s, p), t in unserv.items()], {2: "0"})

    def val(o, k):
        return o[k] if o else None

    def stock(o):
        return None if o is None else IN_STOCK if o["in_stock"] else OUT_OF_STOCK
    _sheet(wb, "Price Change History", ["Product Name", "Variant", "PIN Code", "City", "Search Keyword", "Previous Check", "Current Check",
                                        "Previous Price", "Current Price", "Price Change", "Previous MRP", "Current MRP", "Previous Discount",
                                        "Current Discount", "Previous Stock", "Current Stock", "Previous Delivery", "Current Delivery", "Change"],
           [[c["name"], c["unit"], int(c["pin"]), c["city"], c["keyword"], c["prev_at"], c["at"], val(c["old"], "price"), val(c["new"], "price"),
             c["pct"], val(c["old"], "mrp"), val(c["new"], "mrp"), val(c["old"], "discount"), val(c["new"], "discount"), stock(c["old"]),
             stock(c["new"]), val(c["old"], "delivery"), val(c["new"], "delivery"), ", ".join(c["kinds"])] for c in changes],
           {3: "0", 8: RUPEE, 9: RUPEE, 10: PCT, 11: RUPEE, 12: RUPEE, 13: PCT, 14: PCT}, {15, 16})
    _sheet(wb, "Extraction Errors", ["Run", "PIN Code", "Search Keyword", "State", "Message", "Time"],
           [[t["session_id"], int(t["pin"]), t["keyword"], {"failed": "Failed", "pending": "Not run", "partial": "Partial (stopped)"}[t["state"]],
             t["message"], t["checked"]] for t in tasks if t["state"] != "done"], {2: "0"})
    return _save(path, wb.save)
