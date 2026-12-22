"""Formatted .xlsx export."""
from __future__ import annotations

import os
from collections import Counter
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .models import COLUMNS, IN_STOCK, OUT_OF_STOCK, STATUSES, UNAVAILABLE, UNSERVICEABLE, Record

RUPEE = '"₹"#,##0.00'
STATUS_STYLE = {IN_STOCK: ("C6EFCE", "006100"), OUT_OF_STOCK: ("FFC7CE", "9C0006"),
                UNAVAILABLE: ("FFEB9C", "7F6000"), UNSERVICEABLE: ("D9D9D9", "404040")}
HEAD_FILL = PatternFill("solid", fgColor="1F3864")
HEAD_FONT = Font(name="Calibri", bold=True, color="FFFFFF", size=11)
LINE = Border(*(Side(style="thin", color="D9DEE7"),) * 4)
CENTER = {2, 7, 11, 12, 13}


def _header(ws, titles):
    ws.append(titles)
    for c in ws[1]:
        c.fill, c.font, c.border = HEAD_FILL, HEAD_FONT, LINE
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.row_dimensions[1].height = 32
    ws.freeze_panes = "A2"


def _shown(v, col) -> str:
    if v is None:
        return ""
    return f"₹{v:,.2f}" if col in (8, 9) else f"{v:.1%}" if col == 10 else str(v)


def save_report(records: list[Record], path: Path, failures: list[tuple], summary: dict) -> Path:
    wb = Workbook()
    ws = wb.active
    ws.title = "Blinkit Data"
    _header(ws, COLUMNS)
    widths = [len(h) + 5 for h in COLUMNS]
    band = PatternFill("solid", fgColor="F5F8FC")
    font = Font(name="Calibri", size=11)
    for n, rec in enumerate(records, 2):
        for col, val in enumerate(rec.row(), 1):
            if isinstance(val, str):
                val = ILLEGAL_CHARACTERS_RE.sub("", val)
            c = ws.cell(n, col, val)
            if isinstance(val, str):
                c.data_type = "s"  # a title starting with "=" must never become a formula
            c.border, c.font = LINE, font
            c.alignment = Alignment(vertical="center", horizontal="center" if col in CENTER else None)
            if n % 2:
                c.fill = band
            if col in (8, 9):
                c.number_format = RUPEE
            elif col == 10:
                c.number_format = "0.0%"
            elif col == 2:
                c.number_format = "0"
            widths[col - 1] = max(widths[col - 1], len(_shown(val, col)) + 3)
        bg, fg = STATUS_STYLE[rec.status]
        s = ws.cell(n, 12)
        s.fill, s.font = PatternFill("solid", fgColor=bg), Font(name="Calibri", size=11, bold=True, color=fg)
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = min(w * 1.05, 90)
    ws.auto_filter.ref = f"A1:M{max(ws.max_row, 1)}"
    ws.page_setup.orientation, ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = "landscape", 1, 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_title_rows = "1:1"

    info = wb.create_sheet("Run Summary")
    _header(info, ["Item", "Value"])
    counts = Counter(r.status for r in records)
    for k, v in {**summary, "Total rows": len(records), **{f"{s} rows": counts[s] for s in STATUSES},
                 "Checks that failed": len(failures)}.items():
        info.append([k, v])
    if failures:
        info.append([])
        info.append(["Failed check (PIN / keyword)", "Reason"])
        for c in info[info.max_row]:
            c.fill, c.font = HEAD_FILL, HEAD_FONT
        for pin, kw, why in failures:
            info.append([f"{pin} / {kw}", why])
    info.column_dimensions["A"].width, info.column_dimensions["B"].width = 40, 80
    for row in info.iter_rows(min_row=2):
        for c in row:
            c.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)
            if isinstance(c.value, str):
                c.data_type = "s"

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("~" + path.stem + ".tmp")
    wb.save(tmp)
    try:
        os.replace(tmp, path)
    except PermissionError:  # the report is open in Excel: keep it and save beside it
        path = path.with_name(f"{path.stem}_{datetime.now():%H%M%S}.xlsx")
        os.replace(tmp, path)
    return path
