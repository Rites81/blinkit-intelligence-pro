"""Pages: Product Intelligence, Price Comparison, Availability Tracker, Historical Reports, Alerts, Scheduled Monitoring, Export Center, Settings."""
from __future__ import annotations

import re
import time
from collections import Counter
from datetime import datetime
from html import escape
from pathlib import Path

from PySide6.QtCore import QDate, Qt, QUrl
from PySide6.QtGui import QPixmap
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDateEdit, QDoubleSpinBox, QFileDialog, QFormLayout, QLineEdit,
                               QMessageBox, QSpinBox)

from .db import RULES, ago
from .models import IN_STOCK, OUT_OF_STOCK, UNSERVICEABLE
from .pages_run import Page
from .reporting import comparison, save_csv, save_workbook
from .widgets import SERIES, Cell, Job, LineChart, Table, button, card, fill, label, number, percent, row, rupee, status, when

REPORT_KINDS = "Excel workbook (*.xlsx);;CSV file (*.csv)"


def options(box: QComboBox, first: str, values):
    """Refill a filter, keeping the current choice when it still exists."""
    old = box.currentText()
    box.blockSignals(True)
    box.clear()
    box.addItem(first)
    box.addItems(sorted({str(v) for v in values if v}, key=str.casefold))
    box.setCurrentIndex(max(0, box.findText(old)))
    box.blockSignals(False)


def picked(box: QComboBox) -> str | None:
    return box.currentText() if box.currentIndex() > 0 else None


def runs_into(box: QComboBox, first: str, db, project):
    old = box.currentData()
    box.blockSignals(True)
    box.clear()
    box.addItem(first, None)
    for r in db.q("SELECT id,started,source FROM sessions WHERE project_id=? ORDER BY id DESC LIMIT 300", project):
        box.addItem(f"Run {r['id']} · {datetime.fromisoformat(r['started']):%d %b %Y, %H:%M}" + (" · HAR" if r["source"] != "Live" else ""), r["id"])
    box.setCurrentIndex(max(0, box.findData(old)))
    box.blockSignals(False)


class Products(Page):
    title = "Product Intelligence"

    def __init__(self, app):
        super().__init__(app)
        self.rows, self.shown = [], []
        self.text = QLineEdit(placeholderText="Search product or brand…", clearButtonEnabled=True)
        self.show_ = QComboBox()
        self.show_.addItems(["Matches", "Rejected", "Everything listed"])
        self.kw, self.pin, self.city, self.brand, self.stock = (QComboBox() for _ in range(5))
        self.stock.addItems(["Any stock", IN_STOCK, OUT_OF_STOCK])
        self.lo, self.hi = QSpinBox(maximum=999999, prefix="₹", specialValueText="Min ₹"), QSpinBox(maximum=999999, prefix="₹", specialValueText="Max ₹")
        self.dlo = QSpinBox(maximum=100, suffix="% off", specialValueText="Min %")
        self.dhi = QSpinBox(maximum=100, suffix="% off", specialValueText="Max %")
        self.table = Table(["Product", "Unit", "PIN Code", "City", "Keyword", "MRP", "Price", "Discount", "Delivery", "Status", "Score", "Ad", "Brand"],
                           [270, 75, 75, 100, 120, 75, 75, 75, 90, 105, 55, 40, 110])
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.img, self.info = label("", "muted"), label("Select a product", wrap=True)
        self.img.setFixedSize(220, 180)
        self.img.setAlignment(Qt.AlignCenter)
        self.info.setTextFormat(Qt.RichText)
        self.info.setAlignment(Qt.AlignTop)
        self.net, self.cache, self.want = QNetworkAccessManager(self), {}, ""
        self.count = label()
        side = card(self.img, (self.info, 1), button("Approve match", lambda: self._decide(True), "primary"), button("Reject match", lambda: self._decide(False)),
                    label("Your choice applies to saved and future runs for that keyword.", wrap=True))
        side.setFixedWidth(252)
        fill(self.lay, card(row((self.text, 3), (self.show_, 1), (self.stock, 1), (self.kw, 2)),
                            row((self.pin, 1), (self.city, 1), (self.brand, 1), self.lo, self.hi, self.dlo, self.dhi, button("Reset", self._reset))),
             (row((self.table, 1), side), 1),
             row(self.count, None, button("Export selected…", lambda: self._export(True)), button("Export filtered…", lambda: self._export(False), "primary")))
        self.text.textChanged.connect(self.apply)
        self.show_.currentIndexChanged.connect(self.refresh)
        for b in (self.kw, self.pin, self.city, self.brand, self.stock):
            b.currentIndexChanged.connect(self.apply)
        for s in (self.lo, self.hi, self.dlo, self.dhi):
            s.valueChanged.connect(self.apply)
        self.table.itemSelectionChanged.connect(self._detail)

    def refresh(self):
        rows = self.db.latest(self.app.project, matched=self.show_.currentIndex() == 0)
        self.rows = [r for r in rows if not r["is_match"]] if self.show_.currentIndex() == 1 else rows
        for box, first, key in ((self.kw, "All keywords", "keyword"), (self.pin, "All PIN codes", "pin"), (self.city, "All cities", "city"),
                                (self.brand, "All brands", "brand")):
            options(box, first, (r[key] for r in self.rows))
        self.apply()

    def _reset(self):
        self.text.clear()
        for b in (self.kw, self.pin, self.city, self.brand, self.stock):
            b.setCurrentIndex(0)
        for s in (self.lo, self.hi, self.dlo, self.dhi):
            s.setValue(0)

    def apply(self):
        t = self.text.text().casefold().split()
        kw, pin, city, brand, stock = map(picked, (self.kw, self.pin, self.city, self.brand, self.stock))
        lo, hi, dlo, dhi = self.lo.value(), self.hi.value(), self.dlo.value() / 100, self.dhi.value() / 100

        def ok(r):
            hay = f"{r['name']} {r['brand']}".casefold()
            d = r["discount"] or 0
            return (all(w in hay for w in t) and (not kw or r["keyword"] == kw) and (not pin or r["pin"] == pin) and (not city or r["city"] == city)
                    and (not brand or r["brand"] == brand) and (not stock or bool(r["in_stock"]) == (stock == IN_STOCK))
                    and (not lo or (r["price"] or 0) >= lo) and (not hi or (r["price"] is not None and r["price"] <= hi)) and d >= dlo and (not dhi or d <= dhi))
        self.shown = [r for r in self.rows if ok(r)]
        self.table.load(self.shown, lambda r: [
            r["name"], r["unit"], r["pin"], r["city"], r["keyword"], rupee(r["mrp"]), rupee(r["price"]), percent(r["discount"]), r["delivery"],
            status(IN_STOCK if r["in_stock"] else OUT_OF_STOCK), number(r["score"]), "Ad" if r["sponsored"] else "", r["brand"]])
        extra = f" (first {Table.LIMIT:,} shown; exports include all)" if len(self.shown) > Table.LIMIT else ""
        self.count.setText(f"{len(self.shown):,} rows · {len({r['product_id'] for r in self.shown}):,} unique products{extra}")
        self._detail()

    def _detail(self):
        sel = self.table.chosen()
        r = sel[0] if sel else None
        self.want = r["image"] if r else ""
        self.img.clear()
        if not r:
            self.info.setText("Select a product")
            return
        where = [x for x in self.rows if x["product_id"] == r["product_id"] and x["keyword"] == r["keyword"]]
        lines = "".join(f"<br>{x['pin']}: {'₹%g' % x['price'] if x['price'] else '–'} · {escape(x['delivery'] or '')}" for x in where[:8])
        more = f"<br>and {len(where) - 8} more" if len(where) > 8 else ""
        self.info.setText(f"<b>{escape(r['name'])}</b><br>{escape(r['unit'] or '')}<br><br>Match score <b>{r['score']}</b><br>{escape(r['reason'] or '')}"
                          f"<br><br><b>By PIN code</b>{lines}{more}")
        if self.want in self.cache:
            self.img.setPixmap(self.cache[self.want])
        elif self.want.startswith("https://"):
            self.img.setText("Loading image…")
            req = QNetworkRequest(QUrl(self.want))
            req.setTransferTimeout(10000)
            rep = self.net.get(req)
            rep.finished.connect(lambda rep=rep, u=self.want: self._image(rep, u))

    def _image(self, rep, url):
        pm = QPixmap()
        if rep.error() == QNetworkReply.NetworkError.NoError:
            pm.loadFromData(rep.readAll())
        rep.deleteLater()
        if not pm.isNull():
            if len(self.cache) > 300:
                self.cache.clear()
            self.cache[url] = pm.scaled(220, 180, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        if url == self.want:
            self.img.setPixmap(self.cache[url]) if url in self.cache else self.img.setText("Image not available")

    def _decide(self, ok):
        sel = {(r["keyword"], r["product_id"]) for r in self.table.chosen()}
        if not sel:
            QMessageBox.information(self, "Match", "Select one or more products first.")
            return
        for kw, pid in sel:
            self.db.decide(kw, pid, ok)
        self.refresh()

    def _export(self, only):
        rows = self.table.chosen() if only else self.shown
        if not rows:
            QMessageBox.information(self, "Export", "Select one or more products first." if only else "There is nothing to export with these filters.")
            return
        f, _ = QFileDialog.getSaveFileName(self, "Export products", str(self.app.out_dir() / f"Blinkit_Products_{datetime.now():%Y-%m-%d_%H%M}.xlsx"), REPORT_KINDS)
        if f:
            pid = self.app.project
            self.app.export(lambda: save_csv(rows, Path(f)) if f.lower().endswith(".csv") else save_workbook(self.db, Path(f), pid, rows=rows))


class Compare(Page):
    title = "Price Comparison"

    def __init__(self, app):
        super().__init__(app)
        self.groups = []
        self.text = QLineEdit(placeholderText="Search product…", clearButtonEnabled=True)
        self.kw = QComboBox()
        self.multi, self.partial = QCheckBox("Listed in 2+ PIN codes"), QCheckBox("Only in some locations")
        self.table = Table(["Product", "Unit", "PIN codes", "Lowest", "Highest", "Spread", "Max discount", "Only in some locations"],
                           [330, 85, 80, 85, 85, 85, 100, 150])
        self.sub = Table(["PIN Code", "City", "Area", "MRP", "Price", "Discount", "Delivery", "Status", "Position", "Checked"],
                         [80, 120, 150, 80, 80, 80, 95, 110, 90, 140])
        fill(self.lay, card(row((self.text, 2), (self.kw, 1), self.multi, self.partial),
                            label("Same product and variant in the latest check of each PIN code. Lowest and highest use in-stock prices only.")),
             (self.table, 3), label("Prices by PIN code", "h"), (self.sub, 2))
        self.text.textChanged.connect(self.apply)
        self.kw.currentIndexChanged.connect(self.refresh)
        self.multi.toggled.connect(self.apply)
        self.partial.toggled.connect(self.apply)
        self.table.itemSelectionChanged.connect(self._detail)

    def refresh(self):
        rows = self.db.latest(self.app.project)
        have = {r["task_id"] for r in rows}
        empty = [{**t, "name": None, "task_status": t["status"]} for t in self.db.latest_tasks(self.app.project) if t["id"] not in have]
        options(self.kw, "All keywords", (r["keyword"] for r in rows))
        k = picked(self.kw)
        self.groups = comparison([r for r in rows + empty if not k or r["keyword"] == k])
        self.apply()

    def apply(self):
        t = self.text.text().casefold().split()
        show = [g for g in self.groups if all(w in g["name"].casefold() for w in t) and (not self.multi.isChecked() or len(g["rows"]) > 1)
                and (not self.partial.isChecked() or g["partial"])]
        self.table.load(show, lambda g: [g["name"], g["unit"], number(len(g["rows"])), rupee(g["lowest"]), rupee(g["highest"]), rupee(g["spread"]),
                                         percent(g["max_discount"]), "Yes" if g["partial"] else ""])
        if show:
            self.table.selectRow(0)
        self._detail()

    def _detail(self):
        g = self.table.current()

        def cells(r):
            pos = "" if not r["in_stock"] or not g["spread"] else "Lowest" if r["price"] == g["lowest"] else "Highest" if r["price"] == g["highest"] else ""
            return [r["pin"], r["city"], r["area"], rupee(r["mrp"]), rupee(r["price"]), percent(r["discount"]), r["delivery"],
                    status(IN_STOCK if r["in_stock"] else OUT_OF_STOCK), pos, when(r["checked"])]
        self.sub.load(g["rows"] if g else [], cells)


class Availability(Page):
    title = "Availability Tracker"

    def __init__(self, app):
        super().__init__(app)
        self.run_ = QComboBox()
        self.info = label()
        self.grid = Table([], [], sort=False)
        self.grid.setSelectionBehavior(QAbstractItemView.SelectItems)
        self.tech = Table(["PIN Code", "Keyword", "State", "Message", "Time"], [80, 180, 130, 480, 140])
        fill(self.lay, card(row(label("Show"), self.run_, None, self.info)), (self.grid, 3),
             label("Checks without a result (kept apart, so a technical problem is never shown as Out of Stock)", "h"), (self.tech, 1))
        self.run_.setMinimumWidth(270)
        self.run_.currentIndexChanged.connect(self.load)

    def refresh(self):
        runs_into(self.run_, "Latest check of everything", self.db, self.app.project)
        self.load()

    def load(self):
        sid = self.run_.currentData()
        tasks = self.db.q("SELECT * FROM tasks WHERE session_id=? ORDER BY id", sid) if sid else sorted(self.db.latest_tasks(self.app.project), key=lambda t: t["id"])
        kws = list(dict.fromkeys(t["keyword"] for t in tasks))
        pins = list(dict.fromkeys(t["pin"] for t in tasks))[:Table.LIMIT]
        cell = {(t["pin"], t["keyword"]): t for t in tasks}
        place = {}
        for t in tasks:
            if t["city"]:
                place[t["pin"]] = f"{t['area']}, {t['city']}"
        g = self.grid
        g.setColumnCount(2 + len(kws))
        g.setHorizontalHeaderLabels(["PIN Code", "Location", *kws])

        def cells(p):
            out = [p, place.get(p, "")]
            for k in kws:
                t = cell.get((p, k))
                st = "" if not t else t["status"] if t["state"] in ("done", "partial") and t["status"] else "Failed" if t["state"] == "failed" else "Not run"
                c = status(st)
                c.setTextAlignment(Qt.AlignCenter)
                if t:
                    c.setToolTip(f"{p} · {k}\n{st}" + (" (partial)" if t["state"] == "partial" else "") + (f"\n{t['message']}" if t["message"] else ""))
                out.append(c)
            return out
        g.load(pins, cells)
        g.setColumnWidth(0, 80)
        g.setColumnWidth(1, 200)
        for i in range(len(kws)):
            g.setColumnWidth(i + 2, 150)
        n = Counter(t["status"] for t in tasks if t["state"] in ("done", "partial"))
        self.info.setText(" · ".join(f"{k}: {v}" for k, v in n.items()) or "No data yet")
        bad = [t for t in tasks if t["state"] != "done"]
        self.tech.load(bad, lambda t: [t["pin"], t["keyword"], {"failed": "Failed", "pending": "Not run", "partial": "Partial (stopped)"}[t["state"]],
                                       t["message"], when(t["checked"])])


class History(Page):
    title = "Historical Reports"
    FOOT, MAX = "Each check is compared with the previous finished check of the same PIN code and keyword.", 3000
    PERIODS = [("Last 24 hours", 24), ("Last 7 days", 168), ("Last 30 days", 720), ("Last 90 days", 2160), ("Custom dates", 0)]
    KINDS = ["Price decrease", "Price increase", "MRP change", "Went out of stock", "Back in stock", "Delivery change", "New in results", "Not in results"]

    def __init__(self, app):
        super().__init__(app)
        self.period, self.kind, self.pin, self.kw = QComboBox(), QComboBox(), QComboBox(), QComboBox()
        for name, h in self.PERIODS:
            self.period.addItem(name, h)
        self.period.setCurrentIndex(2)
        self.kind.addItems(["All changes", *self.KINDS])
        self.d1, self.d2 = (QDateEdit(QDate.currentDate().addDays(d), calendarPopup=True, displayFormat="dd MMM yyyy") for d in (-30, 0))
        self.sig = QDoubleSpinBox(maximum=100, suffix="%", decimals=1, prefix="Price moves ≥ ")
        self.sig.setToolTip("Hide price changes smaller than this")
        self.chart, self.name = LineChart(210), label("Price history", "h")
        self.note = label()
        self.table = Table(["When", "Product", "Unit", "PIN Code", "City", "Keyword", "Change", "Old price", "New price", "Price change", "Stock", "Delivery"],
                           [130, 240, 70, 75, 100, 110, 230, 80, 80, 90, 190, 140])
        self.rows, self.foot = [], label(self.FOOT)
        fill(self.lay, card(row(self.period, self.d1, self.d2, (self.kind, 1), (self.pin, 1), (self.kw, 1), self.sig)), card(self.name, self.chart, self.note),
             (self.table, 1), row(self.foot, None,
                                  button("Export this period…", self._export, "primary")))
        self.period.currentIndexChanged.connect(self.refresh)
        self.d1.dateChanged.connect(self.refresh)
        self.d2.dateChanged.connect(self.refresh)
        for b in (self.kind, self.pin, self.kw):
            b.currentIndexChanged.connect(self.apply)
        self.sig.valueChanged.connect(self.apply)
        self.table.itemSelectionChanged.connect(self._plot)

    def span(self):
        h = self.period.currentData()
        for d in (self.d1, self.d2):
            d.setVisible(not h)
        if h:
            return ago(h), None
        # Stored times carry the same local offset, so plain text comparison is in order.
        return self.d1.date().toString("yyyy-MM-dd"), self.d2.date().toString("yyyy-MM-dd") + "T23:59:59~"

    def refresh(self):
        a, b = self.span()
        self.rows = self.db.changes(self.app.project, since=a, until=b, limit=self.MAX)
        self.foot.setText(self.FOOT + (f" Newest {self.MAX:,} shown; the export has all." if len(self.rows) >= self.MAX else ""))
        options(self.pin, "All PIN codes", (r["pin"] for r in self.rows))
        options(self.kw, "All keywords", (r["keyword"] for r in self.rows))
        self.apply()

    def apply(self):
        kind, pin, kw, sig = picked(self.kind), picked(self.pin), picked(self.kw), self.sig.value() / 100

        def ok(r):
            if (pin and r["pin"] != pin) or (kw and r["keyword"] != kw) or (kind and kind not in r["kinds"]):
                return False
            small = r["pct"] is not None and abs(r["pct"]) < sig
            return not small or any(not k.startswith("Price") for k in r["kinds"])

        def cells(r):
            a, b = r["old"], r["new"]

            def st(o):
                return "Not listed" if not o else IN_STOCK if o["in_stock"] else OUT_OF_STOCK

            def eta(o):
                return f"{o['eta']} min" if o and o["eta"] else "–"
            return [when(r["at"]), r["name"], r["unit"], r["pin"], r["city"], r["keyword"], ", ".join(r["kinds"]), rupee(a and a["price"]), rupee(b and b["price"]),
                    percent(r["pct"], True), st(a) if st(a) == st(b) else f"{st(a)} → {st(b)}", eta(a) if eta(a) == eta(b) else f"{eta(a)} → {eta(b)}"]
        self.table.load([r for r in self.rows if ok(r)], cells)
        if self.table.rowCount():
            self.table.selectRow(0)
        self._plot()

    def _plot(self):
        r = self.table.current()
        lines, extra = {}, 0
        if r:
            for h in self.db.history(self.app.project, r["product_id"]):
                lines.setdefault(h["pin"], []).append((h["ts"], h["price"]))
            same = {}  # PIN codes with identical prices would hide each other: draw them as one line
            for p in sorted(lines, key=lambda p: (p != r["pin"], p)):
                same.setdefault(tuple(v for _, v in lines[p]), []).append(p)
            lines = {ps[0] + (f" + {len(ps) - 1} with the same price" if len(ps) > 1 else ""): lines[ps[0]] for ps in same.values()}
            extra = len(lines) - len(SERIES)
            order = list(lines)[:len(SERIES)]
            lines = {p: lines[p] for p in sorted(order)}
        self.name.setText(f"Price history: {r['name']} ({r['unit']})" if r else "Price history")
        self.note.setText(f"{extra} more line(s) not drawn" if extra > 0 else "")
        self.note.setVisible(extra > 0)
        self.chart.empty = "No changes in this period. Changes appear from the second run of the same PIN codes and keywords." if not self.rows else LineChart.empty
        self.chart.show_data(lines)

    def _export(self):
        a, b = self.span()
        f, _ = QFileDialog.getSaveFileName(self, "Export", str(self.app.out_dir() / f"Blinkit_History_{datetime.now():%Y-%m-%d_%H%M}.xlsx"), "Excel workbook (*.xlsx)")
        if f:
            pid = self.app.project
            self.app.export(lambda: save_workbook(self.db, Path(f), pid, since=a, until=b))


class Alerts(Page):
    title = "Alerts"

    def __init__(self, app):
        super().__init__(app)
        self.kind = QComboBox()
        for k, (name, unit) in RULES.items():
            self.kind.addItem(name + (" …" if unit else ""), k)
        self.th = QDoubleSpinBox(maximum=9999, decimals=1, value=5)
        self.pin, self.kw = QLineEdit(placeholderText="PIN code (blank = all)"), QLineEdit(placeholderText="Keyword (blank = all)")
        self.rules = Table(["On", "Rule", "PIN code", "Keyword"], [45, 330, 120, 200], sort=False)
        self.hits = Table(["When", "Run", "Alert"], [140, 55, 720])
        fill(self.lay, card(row((self.kind, 2), self.th, (self.pin, 1), (self.kw, 1), button("Add rule", self._add, "primary")), title="New rule"),
             label("Rules (tick to switch on or off; they apply to every project)", "h"), (self.rules, 2), row(None, button("Delete rule", self._delete)),
             label("Alerts", "h"), (self.hits, 3), row(label("Rules are checked at the end of every run."), None, button("Clear alerts", self._clear)))
        self.kind.currentIndexChanged.connect(self._unit)
        self.rules.itemChanged.connect(self._toggle)
        self._unit()

    def _unit(self):
        unit = RULES[self.kind.currentData()][1]
        self.th.setVisible(bool(unit))
        self.th.setSuffix(f" {unit}" if unit else "")

    def refresh(self):
        def cells(r):
            on = Cell("")
            on.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            on.setCheckState(Qt.Checked if r["enabled"] else Qt.Unchecked)
            name, unit = RULES[r["kind"]]
            return [on, name + (f" {r['threshold']:g}{'' if unit == '%' else ' '}{unit}" if unit else ""), r["pin"] or "All", r["keyword"] or "All"]
        self.rules.blockSignals(True)
        self.rules.load(self.db.q("SELECT * FROM rules ORDER BY id"), cells)
        self.rules.blockSignals(False)
        self.hits.load(self.db.q("SELECT a.* FROM alerts a JOIN sessions s ON s.id=a.session_id WHERE s.project_id=? ORDER BY a.id DESC LIMIT 1000", self.app.project),
                       lambda r: [when(r["ts"]), number(r["session_id"]), r["message"]])

    def _toggle(self, it):
        if it.column() == 0:
            self.db.x("UPDATE rules SET enabled=? WHERE id=?", int(it.checkState() == Qt.Checked), it.data(Qt.UserRole)["id"])

    def _add(self):
        pin = self.pin.text().strip()
        if pin and not re.fullmatch(r"[1-9]\d{5}", pin):
            QMessageBox.warning(self, "New rule", "Enter one valid 6-digit PIN code, or leave it blank.")
            return
        k = self.kind.currentData()
        self.db.x("INSERT INTO rules(kind,threshold,pin,keyword) VALUES(?,?,?,?)", k, self.th.value() if RULES[k][1] else 0, pin,
                  " ".join(self.kw.text().split()))
        self.refresh()

    def _delete(self):
        r = self.rules.current()
        if r:
            self.db.x("DELETE FROM rules WHERE id=?", r["id"])
            self.refresh()

    def _clear(self):
        if self.hits.rowCount() and QMessageBox.question(self, "Clear alerts", "Delete all alerts of this project? Product data is kept.") == QMessageBox.Yes:
            self.db.x("DELETE FROM alerts WHERE session_id IN (SELECT id FROM sessions WHERE project_id=?)", self.app.project)
            self.refresh()


class Schedules(Page):
    title = "Scheduled Monitoring"
    EVERY = [("Every hour", 60), ("Every 3 hours", 180), ("Every 6 hours", 360), ("Every 12 hours", 720), ("Every day", 1440), ("Every week", 10080), ("Custom", 0)]

    def __init__(self, app):
        super().__init__(app)
        self.proj, self.every = QComboBox(), QComboBox()
        for n, m in self.EVERY:
            self.every.addItem(n, m)
        self.every.setCurrentIndex(4)
        self.mins = QSpinBox(minimum=30, maximum=43200, value=90, suffix=" min")
        self.table = Table(["On", "Project", "Repeats", "Checks per run", "Next run", "Last run"], [45, 230, 150, 120, 150, 150], sort=False)
        fill(self.lay, card(row(label("Project"), (self.proj, 1), label("  Repeats"), (self.every, 1), self.mins, button("Add schedule", self._add, "primary")),
                            label("Each run uses the keywords and PIN codes saved in the project on the New Extraction page.")),
             (self.table, 1), row(None, button("Run now", self._now), button("Delete", self._delete)),
             label("Schedules run while the app is open or in the system tray. Missed runs are done once, at the next start.", wrap=True))
        self.every.currentIndexChanged.connect(lambda: self.mins.setVisible(not self.every.currentData()))
        self.mins.hide()
        self.table.itemChanged.connect(self._toggle)

    def refresh(self):
        keep = self.proj.currentData()
        self.proj.clear()
        for p in self.db.q("SELECT id,name FROM projects ORDER BY name"):
            self.proj.addItem(p["name"], p["id"])
        self.proj.setCurrentIndex(max(0, self.proj.findData(keep or self.app.project)))
        names = {m: n for n, m in self.EVERY if m}

        def cells(r):
            on = Cell("")
            on.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            on.setCheckState(Qt.Checked if r["enabled"] else Qt.Unchecked)

            def at(t):
                return when(datetime.fromtimestamp(t).astimezone().isoformat()) if t else "–"
            pins, kws = self.app.project_inputs(r["project_id"])
            return [on, r["name"], names.get(r["minutes"], f"Every {r['minutes']} min"), number(len(pins) * len(kws)), at(r["next_run"]) if r["enabled"] else "Off", at(r["last_run"])]
        self.table.blockSignals(True)
        self.table.load(self.db.q("SELECT s.*,p.name FROM schedules s JOIN projects p ON p.id=s.project_id ORDER BY s.id"), cells)
        self.table.blockSignals(False)

    def _add(self):
        pid, m = self.proj.currentData(), self.every.currentData() or self.mins.value()
        if pid == self.app.project:
            self.app.pages["New Extraction"].save_project()
        pins, kws = self.app.project_inputs(pid)
        if not pins or not kws:
            QMessageBox.information(self, "Schedule", "This project has no keywords or PIN codes yet. Add them on the New Extraction page first.")
            return
        self.db.x("INSERT INTO schedules(project_id,minutes,next_run) VALUES(?,?,?)", pid, m, time.time() + m * 60)
        self.refresh()

    def _toggle(self, it):
        if it.column() == 0:
            r, on = it.data(Qt.UserRole), it.checkState() == Qt.Checked
            self.db.x("UPDATE schedules SET enabled=?,next_run=? WHERE id=?", int(on), time.time() + r["minutes"] * 60 if on else r["next_run"], r["id"])
            self.refresh()

    def _now(self):
        r = self.table.current()
        if r and self.app.busy:
            QMessageBox.information(self, "Run now", "Another run is in progress. Try again when it has finished.")
        elif r:
            self.app.run_schedule(self.db.one("SELECT * FROM schedules WHERE id=?", r["id"]))

    def _delete(self):
        r = self.table.current()
        if r and QMessageBox.question(self, "Delete schedule", f"Delete this schedule for “{r['name']}”?") == QMessageBox.Yes:
            self.db.x("DELETE FROM schedules WHERE id=?", r["id"])
            self.refresh()


class Export(Page):
    title = "Export Center"

    def __init__(self, app):
        super().__init__(app)
        self.scope, self.pin, self.kw, self.fmt = QComboBox(), QComboBox(), QComboBox(), QComboBox()
        self.fmt.addItems(["Excel workbook, 9 sheets (.xlsx)", "CSV, 13 columns (.csv)"])
        self.dates = QCheckBox("Only between")
        self.d1, self.d2 = (QDateEdit(QDate.currentDate().addDays(d), calendarPopup=True, displayFormat="dd MMM yyyy") for d in (-7, 0))
        self.folder, self.name = QLineEdit(readOnly=True), QLineEdit(placeholderText="Leave blank for an automatic name")
        self.done = Table(["Created", "File", "Size"], [140, 640, 90])
        self.done.doubleClicked.connect(lambda: self.app.open_path(self.done.current()))
        form = QFormLayout()
        form.setSpacing(10)
        for n, w in (("Data", self.scope), ("PIN code", self.pin), ("Keyword", self.kw), ("Dates", row(self.dates, self.d1, label("and"), self.d2, None)),
                     ("Format", self.fmt), ("Folder", row((self.folder, 1), button("Change…", self._pick))), ("File name", self.name)):
            form.addRow(n, w)
        self.info = label()
        fill(self.lay, card(form, row(self.info, None, button("Export", self._go, "primary")), title="Export data"),
             label("Files in the output folder (double-click to open)", "h"), (self.done, 1))
        self.scope.currentIndexChanged.connect(self._count)
        self.pin.currentIndexChanged.connect(self._count)
        self.kw.currentIndexChanged.connect(self._count)
        self.dates.toggled.connect(self._count)
        self.d1.dateChanged.connect(self._count)
        self.d2.dateChanged.connect(self._count)

    def refresh(self):
        pid = self.app.project
        runs_into(self.scope, "All runs of this project", self.db, pid)
        t = self.db.q("SELECT DISTINCT pin,keyword FROM tasks t JOIN sessions s ON s.id=t.session_id WHERE project_id=?", pid)
        options(self.pin, "All PIN codes", (r["pin"] for r in t))
        options(self.kw, "All keywords", (r["keyword"] for r in t))
        out = self.app.out_dir()
        self.folder.setText(str(out))
        files = sorted((f for f in out.glob("*") if f.suffix in (".xlsx", ".csv") and f.name[:1] != "~"), key=lambda f: -f.stat().st_mtime)[:200]
        self.done.load([str(f) for f in files], lambda f: [when(datetime.fromtimestamp(Path(f).stat().st_mtime).isoformat()), Path(f).name,
                                                         number(max(1, Path(f).stat().st_size // 1024))])
        self.done.setHorizontalHeaderLabels(["Created", "File", "Size (KB)"])
        self._count()

    def picks(self) -> dict:
        d = {"session": self.scope.currentData(), "pin": picked(self.pin), "keyword": picked(self.kw)}
        for w in (self.d1, self.d2):
            w.setEnabled(self.dates.isChecked())
        if self.dates.isChecked():
            d |= {"since": self.d1.date().toString("yyyy-MM-dd"), "until": self.d2.date().toString("yyyy-MM-dd") + "T23:59:59~"}
        return d

    def _count(self):
        w, v = self.db.scope(project=self.app.project, **self.picks())
        n = self.db.one(f"SELECT COUNT(*) n FROM tasks t JOIN sessions s ON s.id=t.session_id WHERE t.state IN ('done','partial') AND {w}", *v)["n"]
        self.info.setText(f"{n:,} finished checks selected")
        return n

    def _pick(self):
        self.app.pick_out()
        self.refresh()

    def _go(self):
        if not self._count():
            QMessageBox.information(self, "Export", "There is no data for this selection.")
            return
        csv_ = self.fmt.currentIndex() == 1
        name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", self.name.text()).strip(" .") or f"Blinkit_Export_{datetime.now():%Y-%m-%d_%H%M%S}"
        name = re.sub(r"\.(xlsx|csv)$", "", name, flags=re.I)
        path, pid, sc = self.app.out_dir() / (name + (".csv" if csv_ else ".xlsx")), self.app.project, self.picks()
        if path.exists() and QMessageBox.question(self, "Replace file", f"“{path.name}” already exists. Replace it?") != QMessageBox.Yes:
            return
        self.app.export(lambda: save_csv(self.db.rows(project=pid, **sc), path) if csv_ else save_workbook(self.db, path, pid, **sc))


class SettingsPage(Page):
    title = "Settings"

    def __init__(self, app):
        super().__init__(app)
        s = app.settings
        self.folder = QLineEdit(readOnly=True)

        def spin(key, lo, hi, suffix=""):
            w = QSpinBox(minimum=lo, maximum=hi, value=int(s.get(key)), suffix=suffix)
            w.setFixedWidth(120)
            w.valueChanged.connect(lambda v: s.set(key, v))
            return w

        def check(key, text):
            w = QCheckBox(text)
            w.setChecked(s.on(key))
            w.toggled.connect(lambda v: s.set(key, v))
            return w
        a = QFormLayout()
        a.setSpacing(10)
        a.addRow("Minimum match score", row(spin("threshold", 1, 100), label("0–100. Lower keeps looser matches. Applies to the next run."), None))
        a.addRow("Result pages per search", row(spin("max_pages", 1, 100), label("Upper limit. Searches normally stop earlier, when matches run out."), None))
        a.addRow("Tries per check", row(spin("attempts", 1, 6), None))
        a.addRow("Output folder", row((self.folder, 1), button("Change…", self._pick)))
        self.info = label(wrap=True)
        fill(self.lay, card(a, title="Extraction"),
             card(check("notify", "Show Windows notifications for alerts and finished runs"),
                  check("tray", "When closed with schedules on, keep running in the system tray"), title="App"),
             card(self.info, row(button("Back up data…", self._backup), button("Restore backup…", self._restore), button("Export log…", self._log), None), title="Data"),
             None)

    def refresh(self):
        self.folder.setText(str(self.app.out_dir()))
        n = {t: self.db.one(f"SELECT COUNT(*) n FROM {t}")["n"] for t in ("sessions", "tasks", "products")}
        size = self.db.path.stat().st_size / 1e6
        self.info.setText(f"{n['sessions']:,} runs, {n['tasks']:,} checks and {n['products']:,} product rows ({size:.1f} MB), stored only on this PC.")

    def _pick(self):
        self.app.pick_out()
        self.refresh()

    def _save(self, title, name, kind) -> str:
        return QFileDialog.getSaveFileName(self, title, str(self.app.out_dir() / name), kind)[0]

    def _backup(self):
        f = self._save("Back up data", f"Blinkit_Backup_{datetime.now():%Y-%m-%d_%H%M}.db", "Backup (*.db)")
        if f and Path(f).resolve() != self.db.path.resolve():
            Job(lambda: self.db.backup(Path(f)), lambda _, e: QMessageBox.warning(self, "Backup", f"The backup failed.\n{e}") if e else
                QMessageBox.information(self, "Backup", f"Backup saved:\n{f}"))

    def _restore(self):
        if self.app.busy:
            QMessageBox.information(self, "Restore", "Wait for the current run to finish first.")
            return
        f, _ = QFileDialog.getOpenFileName(self, "Restore backup", str(self.app.out_dir()), "Backup (*.db)")
        if not f or QMessageBox.question(self, "Restore backup", "Replace all current data with this backup?\nA copy of the current data is kept first.") != QMessageBox.Yes:
            return
        try:
            self.db.restore(Path(f))
        except (ValueError, OSError) as e:
            QMessageBox.warning(self, "Restore", str(e))
            return
        self.app.reload_projects()
        QMessageBox.information(self, "Restore", "The backup has been restored.")

    def _log(self):
        f = self._save("Export log", f"Blinkit_Log_{datetime.now():%Y-%m-%d_%H%M}.txt", "Text file (*.txt)")
        if f:
            try:
                Path(f).write_text("\n".join(f"{r['ts']}  Run {r['session_id']}  {r['level'].upper():5}  {r['message']}" for r in
                                             self.db.q("SELECT * FROM logs ORDER BY id")), encoding="utf8")
            except OSError as e:
                QMessageBox.warning(self, "Export log", str(e))
