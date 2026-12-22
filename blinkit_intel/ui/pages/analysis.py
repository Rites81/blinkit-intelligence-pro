"""Product Intelligence, PIN Code Intelligence, Price Comparison, Availability Tracker, Historical Reports."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QDateTime, Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QPixmap
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkRequest
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDateTimeEdit, QDoubleSpinBox, QFileDialog, QFormLayout,
                               QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox, QPushButton,
                               QSplitter, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from ...analytics import engine as an
from ...location.resolver import import_postal_directory
from ...reporting.excel import export_csv, generate_report, safe_filename
from .. import charts, theme
from ..context import run_bg
from ..widgets import Card, DataTable


def page_layout(w: QWidget) -> QVBoxLayout:
    w.setObjectName("Content")
    l = QVBoxLayout(w)
    l.setContentsMargins(24, 16, 24, 16)
    l.setSpacing(12)
    return l


def _btn(text, fn, name=None):
    b = QPushButton(text)
    if name:
        b.setObjectName(name)
    b.clicked.connect(fn)
    return b


# =============================================================== Product Intelligence
class ProductPage(QWidget):
    title = "Product Intelligence"
    COLS = [("Product", "name", "text"), ("Brand", "brand", "text"), ("Category", "category", "text"),
            ("Qty", "quantity", "text"), ("MRP", "mrp", "inr"), ("Price", "selling_price", "inr"),
            ("Discount", "discount_pct", "pct"), ("Availability", "in_stock", "stock"), ("Delivery", "delivery_eta", "text"),
            ("PIN", "pin", "text"), ("City", "city", "text"), ("Keyword", "keyword", "text"),
            ("Relevance", "relevance", "float"), ("Match", "match_label", "text"), ("Sponsored", "sponsored", "bool"),
            ("Last checked", "observed_at", "text"), ("URL", "url", "link")]

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        lay = page_layout(self)
        f = QGridLayout()
        self.f_name = QLineEdit(placeholderText="Product name contains…")
        self.f_brand = QLineEdit(placeholderText="Brand")
        self.f_cat = QLineEdit(placeholderText="Category")
        self.f_pin = QLineEdit(placeholderText="PIN code")
        self.f_city = QLineEdit(placeholderText="City")
        self.f_kw = QComboBox()
        self.f_stock = QComboBox()
        self.f_stock.addItems(["Any stock status", "In stock", "Out of stock"])
        self.f_pmin, self.f_pmax = QDoubleSpinBox(), QDoubleSpinBox()
        self.f_dmin, self.f_dmax = QDoubleSpinBox(), QDoubleSpinBox()
        for sp, mx in ((self.f_pmin, 1e6), (self.f_pmax, 1e6), (self.f_dmin, 100), (self.f_dmax, 100)):
            sp.setRange(0, mx)
            sp.setDecimals(0)
        self.f_pmax.setValue(1e6)
        self.f_dmax.setValue(100)
        self.f_pmin.setPrefix("₹ ≥ ")
        self.f_pmax.setPrefix("₹ ≤ ")
        self.f_dmin.setSuffix("% min")
        self.f_dmax.setSuffix("% max")
        self.f_all = QCheckBox("Include products judged irrelevant (for review)")
        widgets = [self.f_name, self.f_brand, self.f_cat, self.f_kw, self.f_pin, self.f_city, self.f_stock,
                   self.f_pmin, self.f_pmax, self.f_dmin, self.f_dmax, self.f_all]
        for i, w in enumerate(widgets):
            f.addWidget(w, i // 6, i % 6)
        lay.addLayout(f)
        row = QHBoxLayout()
        row.addWidget(_btn("Apply filters", self.refresh, "Primary"))
        row.addWidget(_btn("Reset", self._reset))
        row.addStretch(1)
        row.addWidget(_btn("✓ Approve match", lambda: self._decide("approved")))
        row.addWidget(_btn("✗ Reject match", lambda: self._decide("rejected")))
        row.addWidget(_btn("Export selected (Excel)", lambda: self._export(True)))
        row.addWidget(_btn("Export filtered (CSV)", lambda: self._export(False)))
        lay.addLayout(row)
        split = QSplitter(Qt.Horizontal)
        self.table = DataTable(self.COLS)
        self.table.model_.row_colors = lambda r: "#FFF6F5" if not r["is_match"] else None
        split.addWidget(self.table)
        det = Card("Product details")
        self.img = QLabel("Select a product")
        self.img.setAlignment(Qt.AlignCenter)
        self.img.setMinimumSize(220, 220)
        det.lay.addWidget(self.img)
        self.detail = QLabel()
        self.detail.setWordWrap(True)
        self.detail.setTextFormat(Qt.RichText)
        self.detail.setOpenExternalLinks(True)
        det.lay.addWidget(self.detail)
        det.lay.addStretch(1)
        det.setMaximumWidth(340)
        split.addWidget(det)
        lay.addWidget(split, 1)
        self.count = QLabel()
        self.count.setObjectName("Muted")
        lay.addWidget(self.count)
        self.net = QNetworkAccessManager(self)
        self.net.finished.connect(self._img_loaded)
        self.table.selectionModel().selectionChanged.connect(self._show_detail)
        for le in (self.f_name, self.f_brand, self.f_cat, self.f_pin, self.f_city):
            le.returnPressed.connect(self.refresh)
        ctx.bus.data_changed.connect(self.refresh)
        ctx.bus.project_changed.connect(lambda *_: self.refresh())

    def _reset(self):
        for le in (self.f_name, self.f_brand, self.f_cat, self.f_pin, self.f_city):
            le.clear()
        self.f_kw.setCurrentIndex(0)
        self.f_stock.setCurrentIndex(0)
        self.f_pmin.setValue(0)
        self.f_pmax.setValue(1e6)
        self.f_dmin.setValue(0)
        self.f_dmax.setValue(100)
        self.refresh()

    def refresh(self):
        db, pid = self.ctx.db, self.ctx.project_id
        cur = self.f_kw.currentText()
        self.f_kw.blockSignals(True)
        self.f_kw.clear()
        self.f_kw.addItem("All keywords")
        for r in db.q("SELECT DISTINCT keyword FROM products WHERE project_id=? ORDER BY lower(keyword)", (pid,)):
            self.f_kw.addItem(r["keyword"])
        i = self.f_kw.findText(cur)
        self.f_kw.setCurrentIndex(max(0, i))
        self.f_kw.blockSignals(False)
        flt = {"name": self.f_name.text().strip(), "brand": self.f_brand.text().strip(), "category": self.f_cat.text().strip(),
               "pin": self.f_pin.text().strip(), "city": self.f_city.text().strip(),
               "keyword": self.f_kw.currentText() if self.f_kw.currentIndex() > 0 else None,
               "stock": {1: "in", 2: "out"}.get(self.f_stock.currentIndex()),
               "min_price": self.f_pmin.value() or None, "max_price": self.f_pmax.value() if self.f_pmax.value() < 1e6 else None,
               "min_discount": self.f_dmin.value() or None, "max_discount": self.f_dmax.value() if self.f_dmax.value() < 100 else None}
        rows = an.latest_products(db, pid, matched_only=not self.f_all.isChecked(), filters=flt)
        dec = db.decisions(pid)
        for r in rows:
            d = dec.get((r["keyword"].lower().strip(), r["product_key"]))
            r["match_label"] = {"approved": "Approved", "rejected": "Rejected"}.get(d, "Auto ✓" if r["is_match"] else "Auto ✗")
        self.table.set_rows(rows)
        self.count.setText(f"{len(rows)} product observation(s) (latest per product × PIN). Double-click a URL to open it.")

    def _show_detail(self):
        sel = self.table.selected_rows()
        if not sel:
            return
        r = sel[0]
        disc = f"{r['discount_pct']:.1f}%" if r["discount_pct"] is not None else "—"
        mrp = f"₹{r['mrp']:,.2f}" if r["mrp"] else "—"
        price = f"₹{r['selling_price']:,.2f}" if r["selling_price"] else "—"
        stock = f"<b style='color:{theme.GREEN if r['in_stock'] else theme.RED}'>{'In Stock' if r['in_stock'] else 'Out of Stock'}</b>"
        url = f"<a href='{r['url']}'>Open on Blinkit</a>" if r["url"] else "URL not available"
        self.detail.setText(
            f"<h3>{r['name']}</h3><p>{r['brand'] or ''} · {r['category'] or 'Uncategorised'} · {r['quantity']}</p>"
            f"<p>MRP {mrp} &nbsp; Price <b>{price}</b> &nbsp; Discount {disc}</p><p>{stock} · Delivery {r['delivery_eta'] or '—'}</p>"
            f"<p>PIN {r['pin']} · {r['city'] or ''} {('· ' + r['area']) if r['area'] else ''}</p>"
            f"<p>Keyword '{r['keyword']}' · relevance {r['relevance']:.0f}/100 · {r['match_label']}</p>"
            f"<p>Last checked {r['observed_at']}</p><p>{url}</p>")
        self.img.setText("Loading image…")
        if r["image_url"].startswith("http"):
            self.net.get(QNetworkRequest(QUrl(r["image_url"])))
        else:
            self.img.setText("No image")

    def _img_loaded(self, reply):
        pm = QPixmap()
        if pm.loadFromData(reply.readAll()):
            self.img.setPixmap(pm.scaled(220, 220, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        else:
            self.img.setText("Image unavailable")
        reply.deleteLater()

    def _decide(self, decision):
        sel = self.table.selected_rows()
        if not sel:
            QMessageBox.information(self, "Match review", "Select one or more products first.")
            return
        for r in sel:
            self.ctx.db.set_decision(self.ctx.project_id, r["keyword"], r["product_key"], decision)
        self.ctx.bus.data_changed.emit()

    def _export(self, selected_only):
        rows = self.table.selected_rows() if selected_only else self.table.visible_rows()
        if not rows:
            QMessageBox.information(self, "Export", "No products to export.")
            return
        ids = {r["id"] for r in rows if r.get("is_match")}
        ext = "xlsx" if selected_only else "csv"
        name = safe_filename(f"Blinkit_products_{datetime.now():%Y%m%d_%H%M}.{ext}")
        path, _ = QFileDialog.getSaveFileName(self, "Export", str(Path(self.ctx.settings.output_dir) / name), f"*.{ext}")
        if not path:
            return
        sids = sorted({r["session_id"] for r in rows})
        fn = generate_report if selected_only else export_csv
        try:
            out = fn(self.ctx.db, self.ctx.project_id, path, session_ids=sids, product_ids=ids)
        except Exception as e:
            QMessageBox.warning(self, "Export", str(e))
            return
        self.ctx.bus.notify.emit("Export complete", str(out))
        if not ids:
            QMessageBox.information(self, "Export", "Only relevant (matched) products are written to reports; "
                                                    "approve the selected products first to include them.")


# =============================================================== PIN Code Intelligence
class PinPage(QWidget):
    title = "PIN Code Intelligence"

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        lay = page_layout(self)
        top = QHBoxLayout()
        self.dir_label = QLabel()
        self.dir_label.setObjectName("Muted")
        self.dir_label.setWordWrap(True)
        top.addWidget(self.dir_label, 1)
        top.addWidget(_btn("Import India Post directory (CSV)…", self._import_dir, "Primary"))
        top.addWidget(_btn("Re-resolve all PINs", self._reresolve))
        lay.addLayout(top)
        c = Card("Locations — postal data vs. Blinkit serviceability (independent checks)")
        self.table = DataTable([("PIN", "pin", "text"), ("Area / locality", "area", "text"), ("City", "city", "text"),
                                ("District", "district", "text"), ("State", "state", "text"),
                                ("Postal validity", "postal", "text"), ("Postal source", "source", "text"),
                                ("Blinkit serviceability", "service", "status"), ("Detail", "detail", "text"),
                                ("Last checked", "checked_at", "text")])
        c.lay.addWidget(self.table)
        lay.addWidget(c, 2)
        c2 = Card("Location verification log")
        self.logt = DataTable([("Time", "checked_at", "text"), ("Session", "session_id", "int"), ("PIN", "pin", "text"),
                               ("Result", "status", "status"), ("Delivery", "delivery_eta", "text"), ("Detail", "detail", "text")])
        c2.lay.addWidget(self.logt)
        lay.addWidget(c2, 1)
        ctx.bus.data_changed.connect(self.refresh)

    def refresh(self):
        db = self.ctx.db
        n = self.ctx.resolver.directory_size()
        self.dir_label.setText(
            f"Local India Post directory: <b>{n:,}</b> post office records. " if n else
            "No local postal directory imported yet — PINs are resolved via api.postalpincode.in. For offline use and "
            "city → PIN selection, download the 'All India Pincode Directory' CSV from data.gov.in and import it here.")
        serv = {r["pin"]: dict(r) for r in db.latest_serviceability()}
        pins = {r["pin"] for r in db.q("SELECT pin FROM locations")} | set(serv)
        rows = []
        for p in sorted(pins):
            loc = db.location(p)
            s = serv.get(p, {})
            rows.append({"pin": p, "area": loc["area"] if loc else "", "city": loc["city"] if loc else "",
                         "district": loc["district"] if loc else "", "state": loc["state"] if loc else "",
                         "postal": {1: "Valid", 0: "Invalid"}.get(loc["postal_valid"] if loc else None, "Unknown"),
                         "source": loc["source"] if loc else "", "service": s.get("status", "Not checked"),
                         "detail": s.get("detail", ""), "checked_at": s.get("checked_at", "")})
        self.table.set_rows(rows)
        self.logt.set_rows([dict(r) for r in db.q("SELECT * FROM serviceability_log ORDER BY id DESC LIMIT 500")])

    def _import_dir(self):
        f, _ = QFileDialog.getOpenFileName(self, "India Post pincode directory", "", "CSV (*.csv)")
        if not f:
            return
        self.dir_label.setText("Importing… this can take a minute for the full directory.")
        run_bg(import_postal_directory, self.ctx.db, f,
               on_done=lambda n: (self.ctx.bus.notify.emit("Postal directory imported", f"{n:,} records"), self.refresh()),
               on_error=lambda e: (QMessageBox.warning(self, "Import", e), self.refresh()))

    def _reresolve(self):
        pins = [r["pin"] for r in self.ctx.db.q("SELECT pin FROM locations")]
        run_bg(lambda: [self.ctx.resolver.resolve(p, refresh=True) for p in pins], on_done=lambda _: self.refresh())


# =============================================================== Price Comparison
class ComparisonPage(QWidget):
    title = "Price Comparison"

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        lay = page_layout(self)
        row = QHBoxLayout()
        row.addWidget(QLabel("Keyword:"))
        self.kw = QComboBox()
        self.kw.currentIndexChanged.connect(self._fill)
        row.addWidget(self.kw)
        self.only_multi = QCheckBox("Only products seen in 2+ locations")
        self.only_multi.toggled.connect(self._fill)
        row.addWidget(self.only_multi)
        self.only_partial = QCheckBox("Only 'available in some locations only'")
        self.only_partial.toggled.connect(self._fill)
        row.addWidget(self.only_partial)
        row.addStretch(1)
        legend = QLabel(f"<span style='color:{theme.GREEN}'>■</span> lowest available  "
                        f"<span style='color:{theme.RED}'>■</span> highest available  "
                        f"<span style='color:#B58B00'>■</span> max discount")
        row.addWidget(legend)
        lay.addLayout(row)
        self.table = DataTable([("Product", "name", "text"), ("Variant", "quantity", "text"), ("PIN", "pin", "text"),
                                ("City", "city", "text"), ("Area", "area", "text"), ("MRP", "mrp", "inr"),
                                ("Price", "selling_price", "inr"), ("Discount", "discount_pct", "pct"),
                                ("Availability", "in_stock", "stock"), ("Delivery", "delivery_eta", "text"),
                                ("Spread", "price_spread", "inr"), ("Locations", "locations", "int"),
                                ("Some locations only", "partial_availability", "bool"), ("Last checked", "observed_at", "text")])
        self.table.model_.row_colors = lambda r: ("#DFF3E4" if r["is_lowest"] else "#FBE1DE" if r["is_highest"]
                                                  else "#FFF6D6" if r["is_max_discount"] else None)
        lay.addWidget(self.table, 1)
        note = QLabel("Products are compared only within the same variant: Blinkit product id, or normalised name + pack size "
                      "(e.g. 1 kg = 1000 g). Out-of-stock prices are not counted as 'lowest available'.")
        note.setObjectName("Muted")
        note.setWordWrap(True)
        lay.addWidget(note)
        self.rows = []
        ctx.bus.data_changed.connect(self.refresh)
        ctx.bus.project_changed.connect(lambda *_: self.refresh())

    def refresh(self):
        cur = self.kw.currentText()
        self.kw.blockSignals(True)
        self.kw.clear()
        self.kw.addItem("All keywords")
        for r in self.ctx.db.q("SELECT DISTINCT keyword FROM products WHERE project_id=? AND is_match=1 ORDER BY lower(keyword)", (self.ctx.project_id,)):
            self.kw.addItem(r["keyword"])
        self.kw.setCurrentIndex(max(0, self.kw.findText(cur)))
        self.kw.blockSignals(False)
        self._fill()

    def _fill(self):
        kw = self.kw.currentText() if self.kw.currentIndex() > 0 else None
        rows = an.price_comparison(self.ctx.db, self.ctx.project_id, kw)
        if self.only_multi.isChecked():
            rows = [r for r in rows if r["locations"] > 1]
        if self.only_partial.isChecked():
            rows = [r for r in rows if r["partial_availability"]]
        self.table.set_rows(rows)


# =============================================================== Availability Tracker
class AvailabilityPage(QWidget):
    title = "Availability Tracker"

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        lay = page_layout(self)
        row = QHBoxLayout()
        row.addWidget(QLabel("Session:"))
        self.sess = QComboBox()
        self.sess.setMinimumWidth(320)
        self.sess.currentIndexChanged.connect(self._fill)
        row.addWidget(self.sess)
        row.addStretch(1)
        for s, c in theme.STATUS_COLORS.items():
            if s in an.BUSINESS:
                l = QLabel(f"  {s}  ")
                l.setStyleSheet(f"background:{c}; color:white; border-radius:8px; padding:3px 8px; font-weight:600;")
                row.addWidget(l)
        lay.addLayout(row)
        c = Card("PIN code × keyword matrix (four business states; technical issues shown in grey italics)")
        self.grid = QTableWidget()
        self.grid.setEditTriggers(QTableWidget.NoEditTriggers)
        c.lay.addWidget(self.grid)
        lay.addWidget(c, 2)
        c2 = Card("Technical states (execution log only — not business classifications)")
        self.tech = DataTable([("PIN", "pin", "text"), ("Keyword", "keyword", "text"), ("Technical state", "tech_state", "text"),
                               ("Serviceability check", "serviceability", "text"), ("Error", "error", "text"), ("Attempts", "attempts", "int")])
        c2.lay.addWidget(self.tech)
        lay.addWidget(c2, 1)
        ctx.bus.data_changed.connect(self.refresh)
        ctx.bus.project_changed.connect(lambda *_: self.refresh())

    def refresh(self):
        self.sess.blockSignals(True)
        cur = self.sess.currentData()
        self.sess.clear()
        for s in self.ctx.db.sessions(self.ctx.project_id, 100):
            self.sess.addItem(f"#{s['id']} · {s['started_at']} · {s['status']} · {s['trigger']}", s["id"])
        i = self.sess.findData(cur)
        self.sess.setCurrentIndex(i if i >= 0 else 0)
        self.sess.blockSignals(False)
        self._fill()

    def _fill(self):
        sid = self.sess.currentData()
        self.grid.clear()
        if not sid:
            self.grid.setRowCount(0)
            self.grid.setColumnCount(0)
            self.tech.set_rows([])
            return
        tasks = [dict(t) for t in self.ctx.db.tasks(sid)]
        pins = sorted({t["pin"] for t in tasks})
        kws = sorted({t["keyword"] for t in tasks}, key=str.lower)
        self.grid.setRowCount(len(pins))
        self.grid.setColumnCount(len(kws))
        self.grid.setHorizontalHeaderLabels(kws)
        labels = []
        for p in pins:
            loc = self.ctx.db.location(p)
            labels.append(f"{p}  {loc['city'] if loc else ''}")
        self.grid.setVerticalHeaderLabels(labels)
        for t in tasks:
            r, c = pins.index(t["pin"]), kws.index(t["keyword"])
            if t["availability"]:
                text = t["availability"]
                if t["availability"] in ("In Stock", "Out of Stock"):
                    text += f"\n{t['matched']} match(es) · {t['delivery_eta'] or ''}"
                it = QTableWidgetItem(text)
                it.setBackground(QColor(theme.STATUS_COLORS[t["availability"]]))
                it.setForeground(QColor("white"))
            else:
                it = QTableWidgetItem(t["tech_state"] or t["status"].title())
                it.setForeground(QColor(theme.GREY))
                f = it.font()
                f.setItalic(True)
                it.setFont(f)
                it.setToolTip(t["error"] or "")
            it.setTextAlignment(Qt.AlignCenter)
            self.grid.setItem(r, c, it)
        self.grid.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.grid.verticalHeader().setDefaultSectionSize(46)
        self.tech.set_rows([t for t in tasks if not t["availability"]])


# =============================================================== Historical Reports
class HistoryPage(QWidget):
    title = "Historical Reports"

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        lay = page_layout(self)
        row = QHBoxLayout()
        row.addWidget(QLabel("Period:"))
        self.range = QComboBox()
        self.range.addItems(["Last 24 hours", "Last 7 days", "Last 30 days", "Last 90 days", "All time", "Custom range"])
        self.range.setCurrentIndex(2)
        row.addWidget(self.range)
        self.d_from = QDateTimeEdit(QDateTime.currentDateTime().addDays(-30))
        self.d_to = QDateTimeEdit(QDateTime.currentDateTime())
        for d in (self.d_from, self.d_to):
            d.setCalendarPopup(True)
            d.setDisplayFormat("dd MMM yyyy HH:mm")
            row.addWidget(d)
        self.sig = QDoubleSpinBox()
        self.sig.setRange(0, 100)
        self.sig.setValue(10)
        self.sig.setSuffix(" % = significant")
        row.addWidget(self.sig)
        row.addWidget(_btn("Apply", self.refresh, "Primary"))
        row.addStretch(1)
        lay.addLayout(row)
        self.range.currentIndexChanged.connect(lambda *_: self._toggle_custom())
        self._toggle_custom()
        split = QSplitter(Qt.Vertical)
        c = Card("Observed changes between consecutive checks of the same product at the same PIN")
        self.table = DataTable([("Product", "name", "text"), ("Variant", "quantity", "text"), ("PIN", "pin", "text"),
                                ("Change", "change", "text"), ("Prev price", "prev_price", "inr"), ("Price", "cur_price", "inr"),
                                ("Δ %", "price_change_pct", "float"), ("Prev MRP", "prev_mrp", "inr"), ("MRP", "cur_mrp", "inr"),
                                ("Prev disc.", "prev_discount", "pct"), ("Disc.", "cur_discount", "pct"),
                                ("Prev delivery", "prev_eta", "text"), ("Delivery", "cur_eta", "text"),
                                ("Evidence", "evidence", "text"), ("Checked", "cur_at", "text")])
        self.table.model_.row_colors = lambda r: ("#FFF2CC" if not r["verified"] else
                                                  "#FBE1DE" if r["significant"] and (r["price_change_pct"] or 0) > 0 else
                                                  "#DFF3E4" if r["significant"] else None)
        self.table.selectionModel().selectionChanged.connect(self._plot_selected)
        c.lay.addWidget(self.table)
        split.addWidget(c)
        self.chart_card = Card("Price history (select a row above)")
        self.chart_view = charts.view(charts.price_lines({}), 260)
        self.chart_card.lay.addWidget(self.chart_view)
        split.addWidget(self.chart_card)
        lay.addWidget(split, 1)
        self.summary = QLabel()
        self.summary.setObjectName("Muted")
        lay.addWidget(self.summary)
        ctx.bus.data_changed.connect(self.refresh)
        ctx.bus.project_changed.connect(lambda *_: self.refresh())

    def _toggle_custom(self):
        on = self.range.currentText() == "Custom range"
        self.d_from.setEnabled(on)
        self.d_to.setEnabled(on)

    def _bounds(self):
        label = self.range.currentText()
        if label == "Custom range":
            return (self.d_from.dateTime().toString("yyyy-MM-dd HH:mm:ss"), self.d_to.dateTime().toString("yyyy-MM-dd HH:mm:ss"))
        return an.range_start(label), None

    def refresh(self):
        since, until = self._bounds()
        ch = an.detect_changes(self.ctx.db, self.ctx.project_id, since=since)
        if until:
            ch = [c for c in ch if c["cur_at"] <= until]
        th = self.sig.value()
        for c in ch:
            c["significant"] = c["price_change_pct"] is not None and abs(c["price_change_pct"]) >= th
            c["evidence"] = "Observed" if c["verified"] else "Not verifiable — missing data"
        self.table.set_rows(ch)
        sig = sum(1 for c in ch if c["significant"])
        unv = sum(1 for c in ch if not c["verified"])
        self.summary.setText(f"{len(ch)} change(s); {sig} significant (≥ {th:g}%); {unv} could not be verified because of missing data.")
        self.since, self.until = since, until

    def _plot_selected(self):
        sel = self.table.selected_rows()
        if not sel:
            return
        r = sel[0]
        series = {}
        for o in an.history_series(self.ctx.db, self.ctx.project_id, r["product_key"], start=self.since, end=self.until):
            series.setdefault(f"PIN {o['pin']}", []).append((o["observed_at"], o["selling_price"]))
        self.chart_card.lay.removeWidget(self.chart_view)
        self.chart_view.deleteLater()
        self.chart_view = charts.view(charts.price_lines(series, f"{r['name']} ({r['quantity']})"), 260)
        self.chart_card.lay.addWidget(self.chart_view)
