"""Pages: Dashboard, New Extraction, PIN Code Intelligence."""
from __future__ import annotations

import time
from collections import Counter, defaultdict
from datetime import datetime
from html import escape
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFrame, QGridLayout, QInputDialog, QLineEdit,
                               QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit, QProgressBar, QScrollArea, QSpinBox, QTabWidget,
                               QTextEdit, QVBoxLayout, QWidget)

from . import pincodes, service
from .engine import SPEEDS
from .models import IN_STOCK, OUT_OF_STOCK, UNAVAILABLE, UNSERVICEABLE, parse_keywords, parse_pins
from .widgets import Cell, Donut, Job, Metric, StackedBars, Table, button, card, fill, label, percent, row, rupee, status, when

LOG_COLORS = {"info": "#374151", "ok": "#0c831f", "warn": "#9a6700", "error": "#c62828"}


class Page(QWidget):
    title = ""

    def __init__(self, app):
        super().__init__(objectName="page")
        self.app, self.db = app, app.db
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(18, 16, 18, 16)
        self.lay.setSpacing(12)

    def refresh(self):
        pass


class Dashboard(Page):
    title = "Dashboard"
    KPIS = ["PIN codes", "Keywords", "Unique products", "In stock", "Out of stock", "Unserviceable PINs", "Avg delivery", "Avg discount",
            "Price changes", "Checks completed"]

    def __init__(self, app):
        super().__init__(app)
        grid = QGridLayout()
        grid.setSpacing(10)
        self.k = {}
        for i, name in enumerate(self.KPIS):
            self.k[name] = Metric(name)
            grid.addWidget(self.k[name], i // 5, i % 5)
        self.donut, self.bars = Donut(), StackedBars()
        self.runs = Table(["Run", "Started", "Source", "State", "Done", "Failed"], [50, 140, 80, 95, 70, 60])
        self.alerts = Table(["When", "Alert"], [140, 420])
        self.runs.doubleClicked.connect(self._open_report)
        self.runs.setToolTip("Double-click a run to open its Excel report")
        fill(self.lay, grid, row((card(self.donut, title="Availability"), 4), (card(self.bars, title="Status by keyword (PIN codes)"), 5)),
             (row((card(self.runs, title="Recent runs"), 1), (card(self.alerts, title="Alerts"), 1)), 1))

    def refresh(self):
        pid = self.app.project
        tasks, prods = self.db.latest_tasks(pid), self.db.latest(pid)
        eta = [p["eta"] for p in prods if p["in_stock"] and p["eta"]]
        disc = [p["discount"] for p in prods if p["discount"] is not None]
        last = self.db.one("SELECT MAX(id) id FROM sessions WHERE project_id=?", pid)["id"]
        moved = sum(c["pct"] is not None for c in self.db.changes(pid, session=last)) if last else 0
        n = self.db.one("SELECT COUNT(*) n FROM tasks t JOIN sessions s ON s.id=t.session_id WHERE s.project_id=? AND t.state='done'", pid)["n"]
        for name, v in zip(self.KPIS, (
                len({t["pin"] for t in tasks}), len({t["keyword"] for t in tasks}), len({p["product_id"] for p in prods}),
                sum(p["in_stock"] for p in prods), sum(not p["in_stock"] for p in prods),
                len({t["pin"] for t in tasks if t["status"] == UNSERVICEABLE}), f"{sum(eta) / len(eta):.0f} min" if eta else None,
                f"{sum(disc) / len(disc):.1%}" if disc else None, moved, n)):
            self.k[name].set(v)
        self.donut.show_data(Counter(t["status"] for t in tasks))
        by = defaultdict(Counter)
        for t in tasks:
            by[t["keyword"]][t["status"]] += 1
        self.bars.show_data(sorted(by.items(), key=lambda x: x[0].casefold()))
        self.runs.load(self.db.q("""SELECT s.*,SUM(t.state='done') done,COUNT(t.id) total,SUM(t.state='failed') failed FROM sessions s
            LEFT JOIN tasks t ON t.session_id=s.id WHERE project_id=? GROUP BY s.id ORDER BY s.id DESC LIMIT 50""", pid),
                       lambda r: [Cell(str(r["id"]), r["id"]), when(r["started"]), r["source"], r["state"], f"{r['done'] or 0} / {r['total']}", r["failed"] or 0])
        self.alerts.load(self.db.q("SELECT a.* FROM alerts a JOIN sessions s ON s.id=a.session_id WHERE s.project_id=? ORDER BY a.id DESC LIMIT 50", pid),
                         lambda r: [when(r["ts"]), r["message"]])

    def _open_report(self):
        r = self.runs.current()
        if r:
            self.app.open_path(r["report"])


class CityDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Add PIN codes by city")
        self.resize(440, 560)
        lay = QVBoxLayout(self)
        self.search = QLineEdit(placeholderText="Search city or state…", clearButtonEnabled=True)
        self.list = QListWidget()
        for name, pins in pincodes.cities().items():
            it = QListWidgetItem(f"{name}  ({len(pins)} PINs)", self.list)
            it.setData(Qt.UserRole, name)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Unchecked)
        self.limit = QSpinBox(minimum=0, maximum=500, value=10)
        self.info = label()
        box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.ok = box.button(QDialogButtonBox.Ok)
        self.ok.setText("Add PIN codes")
        fill(lay, self.search, self.list, row(label("PIN codes to add per city (0 = all)"), None, self.limit), self.info, box)
        self.search.textChanged.connect(self._filter)
        self.list.itemChanged.connect(self._count)
        self.limit.valueChanged.connect(self._count)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        self._count()

    def _filter(self, text):
        for i in range(self.list.count()):
            self.list.item(i).setHidden(text.casefold().strip() not in self.list.item(i).text().casefold())

    def pins(self) -> list[str]:
        lim, out = self.limit.value(), []
        for i in range(self.list.count()):
            it = self.list.item(i)
            if it.checkState() == Qt.Checked:
                p = pincodes.cities()[it.data(Qt.UserRole)]
                out += p[:lim] if lim else p
        return list(dict.fromkeys(out))

    def _count(self, *_):
        n = len(self.pins())
        self.info.setText(f"{n} PIN code(s) selected")
        self.ok.setEnabled(n > 0)


class ListsDialog(QDialog):
    """Saved keyword lists, with an optional group."""

    def __init__(self, page):
        super().__init__(page)
        self.page, self.db = page, page.db
        self.setWindowTitle("Saved keyword lists")
        self.resize(520, 380)
        self.table = Table(["List", "Group", "Keywords"], [140, 110, 230])
        self.name, self.grp = QLineEdit(placeholderText="List name"), QLineEdit(placeholderText="Group (optional)")
        fill(QVBoxLayout(self), self.table, row(button("Load", lambda: self._load(False), "primary"), button("Add to current", lambda: self._load(True)),
                                                button("Delete", self._delete), None),
             label("Save the current keywords as a list"), row(self.name, self.grp, button("Save", self._save)))
        self._show()

    def _show(self):
        self.table.load(self.db.q("SELECT * FROM lists ORDER BY grp,name"), lambda r: [r["name"], r["grp"], r["keywords"].replace("\n", ", ")])

    def _load(self, add):
        r = self.table.current()
        if r:
            old = self.page.kw.toPlainText().strip() + "\n" if add else ""
            self.page.kw.setPlainText("\n".join(parse_keywords(old + r["keywords"])))
            self.accept()

    def _delete(self):
        r = self.table.current()
        if r and QMessageBox.question(self, "Delete list", f"Delete the list “{r['name']}”?") == QMessageBox.Yes:
            self.db.x("DELETE FROM lists WHERE name=?", r["name"])
            self._show()

    def _save(self):
        name, kws = self.name.text().strip(), parse_keywords(self.page.kw.toPlainText())
        if not name or not kws:
            QMessageBox.information(self, "Save list", "Enter a list name, and at least one keyword on the page.")
            return
        if self.db.one("SELECT 1 FROM lists WHERE name=?", name) and QMessageBox.question(
                self, "Replace list", f"Replace the existing list “{name}”?") != QMessageBox.Yes:
            return
        self.db.x("INSERT OR REPLACE INTO lists VALUES(?,?,?)", name, self.grp.text().strip(), "\n".join(kws))
        self._show()


class Input(QPlainTextEdit):
    def __init__(self, hint, h=84):
        super().__init__(placeholderText=hint)
        self.h = h
        self.setMinimumHeight(56)

    def sizeHint(self):
        return QSize(200, self.h)


class Extraction(Page):
    title = "New Extraction"

    def __init__(self, app):
        super().__init__(app)
        s = app.settings
        self.kw, self.kw_info = Input("cervical collar\ndigital bp machine"), label(wrap=True)
        self.neg = Input("pillow, dog\nmilk: powder, bread", 56)
        self.neg.setToolTip("One line for all keywords, or “keyword: words” for a single keyword")
        self.pins, self.pin_info = Input("110001, 560001"), label(wrap=True)
        self.pin_info.setTextFormat(Qt.RichText)
        self.workers = QSpinBox(minimum=1, maximum=5, value=int(s.get("workers")))
        self.workers.valueChanged.connect(lambda v: s.set("workers", v))
        self.speed = QComboBox()
        self.speed.addItems(list(SPEEDS))
        self.speed.setCurrentText(s.get("speed"))
        self.speed.currentTextChanged.connect(lambda v: s.set("speed", v))
        self.bg = QCheckBox("Run browser in the background (minimised)")
        self.bg.setChecked(s.on("background"))
        self.bg.toggled.connect(lambda v: s.set("background", v))
        self.inputs = QWidget(objectName="page")
        fill(col := QVBoxLayout(self.inputs),
             (card(self.kw, self.kw_info, row(button("Import file…", self._import_kw, tip="CSV, TXT or XLSX: the first column is used"),
                                              button("Saved lists…", lambda: ListsDialog(self).exec()), None), title="Keywords"), 3),
             card(self.neg, title="Words to exclude (optional)"),
             (card(self.pins, self.pin_info, row(button("By city…", self._cities), button("Import file…", self._import_pins), None,
                                                 button("Clear", self.pins.clear)), title="PIN codes"), 3),
             card(row(label("PIN codes at once"), self.workers, label("  Speed"), (self.speed, 1)), self.bg, title="Run options"))
        col.setContentsMargins(0, 0, 6, 0)
        scroll = QScrollArea(widgetResizable=True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(self.inputs)
        scroll.setFixedWidth(372)

        self.start_b = button("Start", self.start, "primary")
        self.pause_b = button("Pause", self.pause)
        self.stop_b = button("Stop", self.stop, "danger")
        self.retry_b = button("Retry failed", self.retry, tip="Run the failed checks of the latest run again")
        self.cont_b = button("Continue unfinished", self.resume, tip="Finish the latest stopped or interrupted run")
        self.clear_b = button("Clear", self.clear, tip="Clear this screen. Saved data is kept.")
        self.har_b = button("Import HAR…", self._har, tip="Use a network log saved from your own browser")
        self.m = {k: Metric(k) for k in ("Products", "Checks", "Failed", "Elapsed", "Time left")}
        self.task = label("Ready", "h")
        self.bar = QProgressBar(value=0)
        self.log = QTextEdit(readOnly=True)
        self.log.document().setMaximumBlockCount(3000)
        self.table = Table(["PIN Code", "City", "Area", "Keyword", "Product", "Unit", "MRP", "Price", "Discount", "Delivery", "Status"],
                           [75, 100, 120, 120, 300, 80, 75, 75, 75, 95, 140])
        self.tabs = QTabWidget()
        self.tabs.addTab(self.log, "Live log")
        self.tabs.addTab(self.table, "Results")
        self.open_b = button("Open Excel report", lambda: app.open_path(self.report), "primary")
        right = QVBoxLayout()
        right.setSpacing(12)
        fill(right, row(self.start_b, self.pause_b, self.stop_b, None, self.clear_b), row(self.retry_b, self.cont_b, None, self.har_b),
             row(*self.m.values()),
             card(self.task, self.bar), (self.tabs, 1), row(None, button("Open output folder", app.open_out), self.open_b))
        fill(self.lay, (row(scroll, (right, 1)), 1))
        self.kw.textChanged.connect(self.validate)
        self.pins.textChanged.connect(self.validate)
        self.clock = QTimer(self, interval=500)
        self.clock.timeout.connect(self._tick)
        self.report = None
        self.paused_at, self.paused_for = None, 0.0
        self.t0, self.items, self.prog = 0.0, 0, (0, 0)
        self.load_project()

    # ---- inputs
    def load_project(self):
        p = self.db.one("SELECT * FROM projects WHERE id=?", self.app.project)
        for box, k in ((self.kw, "keywords"), (self.pins, "pins"), (self.neg, "negatives")):
            box.setPlainText(p[k] or "")
        self.validate()

    def save_project(self):
        self.db.x("UPDATE projects SET keywords=?,pins=?,negatives=? WHERE id=?", self.kw.toPlainText(), self.pins.toPlainText(),
                  self.neg.toPlainText(), self.app.project)

    def refresh(self):
        self.validate()

    def validate(self):
        raw = [k for k in self.kw.toPlainText().replace(";", ",").replace("\n", ",").split(",") if k.strip()]
        kws = parse_keywords(self.kw.toPlainText())
        dup = len(raw) - len(kws)
        self.kw_info.setText(f"{len(kws)} keyword(s)" + (f" · {dup} duplicate(s) ignored" if dup else ""))
        ok, bad = parse_pins(self.pins.toPlainText())
        dup = len(self.pins.toPlainText().replace(",", " ").replace(";", " ").split()) - len(ok) - len(bad)
        unknown = [p for p in ok if not pincodes.lookup(p)]
        parts = [f"{len(ok)} valid"] + ([f"{dup} duplicate(s) ignored"] if dup > 0 else [])
        if bad:
            parts.append(f"<span style='color:#c62828'>{len(bad)} invalid: {', '.join(escape(b[:10]) for b in bad[:4])}</span>")
        if unknown:
            parts.append(f"<span style='color:#9a6700'>{len(unknown)} not in the PIN directory: {', '.join(unknown[:3])}</span>")
        self.pin_info.setText(" · ".join(parts))
        n = len(kws) * len(ok)
        busy = self.app.busy
        self.start_b.setText(f"Start ({n:,} checks)" if n and not bad else "Start")
        self.start_b.setEnabled(bool(n and not bad and not busy))
        self.inputs.setEnabled(not busy)
        self.stop_b.setEnabled(busy)
        self.pause_b.setEnabled(busy)
        last = self._last()
        self.retry_b.setEnabled(not busy and bool(last and self.db.open_tasks(last, ("failed",))))
        self.cont_b.setEnabled(not busy and bool(last and self.db.open_tasks(last, ("pending", "partial"))))
        self.clear_b.setEnabled(not busy)
        self.har_b.setEnabled(not busy)
        self.open_b.setEnabled(bool(self.report))

    def _last(self):
        return self.db.one("SELECT MAX(id) id FROM sessions WHERE project_id=? AND source='Live'", self.app.project)["id"]

    def _file(self, kinds) -> str:
        return QFileDialog.getOpenFileName(self, "Import file", "", kinds)[0]

    def _import(self, box, sep):
        f = self._file("Lists (*.csv *.txt *.xlsx)")
        if f:
            try:
                vals = service.read_column(Path(f))
            except Exception as e:  # noqa: BLE001 - any unreadable file
                QMessageBox.warning(self, "Import file", f"This file could not be read.\n{e}")
                return
            old = box.toPlainText().strip()
            box.setPlainText((old + "\n" if old else "") + sep.join(vals))

    def _import_kw(self):
        self._import(self.kw, "\n")

    def _import_pins(self):
        self._import(self.pins, ", ")

    def add_pins(self, pins):
        have, _ = parse_pins(self.pins.toPlainText())
        old = self.pins.toPlainText().strip()
        self.pins.setPlainText((old + "\n" if old else "") + ", ".join(p for p in pins if p not in have))

    def _cities(self):
        d = CityDialog(self)
        if d.exec():
            self.add_pins(d.pins())

    def _har(self):
        f = self._file("Network log (*.har)")
        if not f:
            return
        pin, ok = QInputDialog.getText(self, "Import HAR", "PIN code that was selected on Blinkit when you saved this file:")
        pin = pin.strip()
        if not ok:
            return
        if parse_pins(pin)[0] != [pin]:
            QMessageBox.warning(self, "Import HAR", "Enter one valid 6-digit PIN code.")
            return
        self.save_project()
        self.task.setText("Importing…")
        thr, pid = int(self.app.settings.get("threshold")), self.app.project

        def done(res, err):
            self.task.setText("Ready")
            if err:
                QMessageBox.warning(self, "Import HAR", str(err))
            else:
                self.add_log("ok", f"Imported {res[1]} products from the HAR file as run {res[0]}.")
                self.app.data_changed()
        Job(lambda: service.import_har(self.db, pid, Path(f), pin, thr), done)

    # ---- running
    def start(self):
        kws, (pins, bad) = parse_keywords(self.kw.toPlainText()), parse_pins(self.pins.toPlainText())
        if kws and pins and not bad and not self.app.busy:
            self.save_project()
            self.app.start_run(self.db.new_session(self.app.project, pins, kws))

    def retry(self):
        sid = self._last()
        # Only the failed checks: anything unfinished stays available under "Continue unfinished".
        self.app.start_run(sid, only=("failed",))

    def resume(self):
        self.app.start_run(self._last(), only=("pending", "partial"))

    def pause(self):
        on = self.pause_b.text() == "Pause"
        self.app.run.engine.pause(on)
        self.pause_b.setText("Resume" if on else "Pause")
        if on:
            self.paused_at = time.monotonic()
            self.task.setText("Paused (current searches finish first)")
        else:
            self.paused_for += time.monotonic() - self.paused_at
            self.paused_at = None
        self.add_log("info", "Paused" if on else "Resumed")

    def stop(self):
        if self.app.busy:
            self.stop_b.setEnabled(False)
            self.pause_b.setEnabled(False)
            self.task.setText("Stopping and saving…")
            self.app.run.engine.stop()

    def clear(self):
        self.log.clear()
        self.table.setRowCount(0)
        self.tabs.setTabText(1, "Results")
        self.items, self.prog, self.report = 0, (0, 0), None
        for m in self.m.values():
            m.set(None)
        self.bar.setValue(0)
        self.task.setText("Ready")
        self.validate()

    def began(self, total):
        self.clear()
        self.bar.setMaximum(total)
        self.prog = (0, total)
        self.m["Checks"].set(f"0 / {total}")
        self.m["Products"].set(0)
        self.m["Failed"].set(0)
        self.paused_at, self.paused_for = None, 0.0
        self.pause_b.setText("Pause")
        self.task.setText("Opening browser…")
        self.t0 = time.monotonic()
        self.clock.start()
        self.validate()

    def ended(self, run):
        self.clock.stop()
        self._tick()
        self.pause_b.setText("Pause")
        self.report = str(run.report) if run.report else None
        e = run.engine
        self.task.setText(("Finished" if e.done >= e.total else f"Stopped after {e.done} of {e.total} checks") + ("; report saved" if self.report else ""))
        self.m["Time left"].set(None)
        self.validate()

    @staticmethod
    def hms(s):
        s = int(s)
        return f"{s // 3600:02}:{s // 60 % 60:02}:{s % 60:02}"

    def _tick(self):
        el = (self.paused_at or time.monotonic()) - self.t0 - self.paused_for
        self.m["Elapsed"].set(self.hms(el))
        d, t = self.prog
        if d and d < t:
            self.m["Time left"].set("~" + self.hms(el / d * (t - d)))

    def add_log(self, level, msg):
        self.log.append(f"<span style='color:#9ca3af'>{datetime.now():%H:%M:%S}</span> <span style='color:{LOG_COLORS[level]}'>{escape(msg)}</span>")

    def on_event(self, kind, data):
        if kind == "log":
            self.add_log(*data)
        elif kind == "task" and self.stop_b.isEnabled() and not self.paused_at:
            self.task.setText(data)
        elif kind == "progress":
            self.prog = data
            self.bar.setValue(data[0])
            self.m["Checks"].set(f"{data[0]} / {data[1]}")
        elif kind == "failed":
            self.m["Failed"].set(data)
        elif kind == "records":
            self.items += sum(r.price is not None for r in data)
            self.m["Products"].set(self.items)
            self.table.setSortingEnabled(False)
            for r in data:
                self.table.add(None, [r.pin, r.city, r.area, r.keyword, r.name, r.unit or "N/A", rupee(r.mrp), rupee(r.price), percent(r.discount),
                                      r.delivery, status(r.status)])
            self.table.setSortingEnabled(True)
            self.tabs.setTabText(1, f"Results ({self.table.rowCount():,})")


class Pins(Page):
    title = "PIN Code Intelligence"

    def __init__(self, app):
        super().__init__(app)
        self.box, self.info = Input("Paste PIN codes here", 64), label()
        self.check_b = button("Check serviceability on Blinkit", self._check, "primary")
        self.search = QLineEdit(placeholderText="Search area, city, district, state or PIN…", clearButtonEnabled=True)
        self.table = Table(["PIN Code", "Area", "City", "District", "State", "On Blinkit", "Detail", "Last checked"],
                           [80, 170, 130, 140, 130, 120, 280, 140])
        fill(self.lay, card(self.box, row(button("Resolve", self.refresh), self.check_b, button("By city…", self._cities),
                                          button("Send to New Extraction", self._send), None, self.info), title="PIN codes to look up"),
             row((self.search, 1), label("Searches all 19,586 PIN codes when the box above is empty")), (self.table, 1))
        self.box.textChanged.connect(self.refresh)
        self.search.textChanged.connect(self.refresh)

    def refresh(self):
        pins, bad = parse_pins(self.box.toPlainText())
        text = self.search.text().casefold().strip()
        seen = {r["pin"]: r for r in self.db.q("SELECT * FROM locations")}
        if not pins:
            pins = pincodes.search(text, 500) if text else list(seen)
            text = ""
        rows = []
        for p in pins:
            i, s = pincodes.lookup(p), seen.get(p)
            r = {"pin": p, "area": (s or {}).get("area") or (i.area if i else ""), "city": (s or {}).get("city") or (i.city if i else ""),
                 "district": i.district if i else "", "state": i.state if i else "", "seen": s, "known": bool(i)}
            if not text or text in " ".join(str(v) for k, v in r.items() if k != "seen").casefold():
                rows.append(r)
        self.table.load(rows, self._cells)
        ok = sum(bool(r["seen"] and r["seen"]["serviceable"]) for r in rows)
        self.info.setText(f"{len(rows)} shown · {ok} serviceable" + (f" · {len(bad)} invalid: {', '.join(bad[:4])}" if bad else ""))
        self.check_b.setEnabled(not self.app.busy and bool(parse_pins(self.box.toPlainText())[0]))

    @staticmethod
    def _cells(r):
        s = r["seen"]
        c = status(IN_STOCK if s and s["serviceable"] else OUT_OF_STOCK if s else "")
        c.setText("Serviceable" if s and s["serviceable"] else UNSERVICEABLE if s else "Not checked")
        note = (s["note"] or s["address"]) if s else "" if r["known"] else "Not in the India Post directory"
        return [r["pin"], r["area"], r["city"], r["district"], r["state"], c, note, when(s["checked"]) if s else ""]

    def _cities(self):
        d = CityDialog(self)
        if d.exec():
            self.box.setPlainText(", ".join(dict.fromkeys(parse_pins(self.box.toPlainText())[0] + d.pins())))

    def _check(self):
        self.app.start_run(None, pins=parse_pins(self.box.toPlainText())[0])

    def _send(self):
        pins = [r["pin"] for r in self.table.chosen()] or parse_pins(self.box.toPlainText())[0]
        if pins and not self.app.busy:
            self.app.pages["New Extraction"].add_pins(pins)
            self.app.go("New Extraction")
