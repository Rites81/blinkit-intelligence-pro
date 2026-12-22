"""New Extraction: project, keywords, PIN codes / cities, validation and execution management."""
from __future__ import annotations

import json
import time

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QFileDialog, QGridLayout, QHBoxLayout, QInputDialog, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit, QProgressBar,
                               QPushButton, QSplitter, QTableWidget, QTableWidgetItem, QTabWidget, QTextEdit,
                               QVBoxLayout, QWidget, QHeaderView)

from ...core.validation import parse_keywords, parse_pins, read_tabular_file, split_entries
from ...integration.har_import import import_har
from .. import theme
from ..context import run_bg
from ..widgets import Card


def _fmt_secs(s):
    if s is None:
        return "—"
    s = int(s)
    return f"{s // 3600:d}:{s % 3600 // 60:02d}:{s % 60:02d}"


class ExtractionPage(QWidget):
    title = "New Extraction"

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.setObjectName("Content")
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 16, 24, 16)
        root.setSpacing(12)

        # ---------- project bar
        pb = QHBoxLayout()
        pb.addWidget(QLabel("Project:"))
        self.project_box = QComboBox()
        self.project_box.setMinimumWidth(260)
        self.project_box.activated.connect(self._project_selected)
        pb.addWidget(self.project_box)
        b = QPushButton("＋ New project")
        b.clicked.connect(self._new_project)
        pb.addWidget(b)
        b = QPushButton("Save configuration")
        b.clicked.connect(self._save_config)
        pb.addWidget(b)
        pb.addStretch(1)
        root.addLayout(pb)

        split = QSplitter(Qt.Horizontal)
        root.addWidget(split, 1)

        # ---------- left: inputs
        left = QTabWidget()
        split.addWidget(left)

        # keywords tab
        kw = QWidget()
        kl = QVBoxLayout(kw)
        kl.addWidget(QLabel("Product keywords — comma separated or one per line"))
        self.kw_text = QPlainTextEdit()
        self.kw_text.setPlaceholderText("Digital BP Machine\nCervical Collar\nAmul Butter, Toned Milk")
        kl.addWidget(self.kw_text, 1)
        row = QHBoxLayout()
        for text, fn in [("Import CSV/Excel", self._import_keywords), ("Save as list…", self._save_kw_list),
                         ("Check duplicates", self._check_keywords)]:
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        kl.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(QLabel("Saved lists:"))
        self.kw_lists = QComboBox()
        row.addWidget(self.kw_lists, 1)
        b = QPushButton("Load")
        b.clicked.connect(self._load_kw_list)
        row.addWidget(b)
        kl.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(QLabel("Negative keywords (per keyword, e.g.  cervical collar: dog, pet):"))
        kl.addLayout(row)
        self.neg_text = QPlainTextEdit()
        self.neg_text.setMaximumHeight(70)
        self.neg_text.setPlaceholderText("cervical collar: dog, pet, cat")
        kl.addWidget(self.neg_text)
        self.kw_status = QLabel()
        self.kw_status.setObjectName("Muted")
        self.kw_status.setWordWrap(True)
        kl.addWidget(self.kw_status)
        left.addTab(kw, "Keywords")

        # PIN tab
        pw = QWidget()
        pl = QVBoxLayout(pw)
        pl.addWidget(QLabel("Indian 6-digit PIN codes — comma separated or one per line"))
        self.pin_text = QPlainTextEdit()
        self.pin_text.setPlaceholderText("110001, 400001\n560034")
        pl.addWidget(self.pin_text, 1)
        row = QHBoxLayout()
        for text, fn in [("Import CSV/Excel", self._import_pins), ("Validate & resolve locations", self._validate_pins)]:
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        pl.addLayout(row)
        self.pin_table = QTableWidget(0, 6)
        self.pin_table.setHorizontalHeaderLabels(["PIN", "Postal status", "Area / locality", "City", "District", "State"])
        self.pin_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.pin_table.verticalHeader().setVisible(False)
        pl.addWidget(self.pin_table, 1)
        self.pin_status = QLabel()
        self.pin_status.setObjectName("Muted")
        self.pin_status.setWordWrap(True)
        pl.addWidget(self.pin_status)
        left.addTab(pw, "PIN Codes")

        # City tab
        cw = QWidget()
        cl = QVBoxLayout(cw)
        note = QLabel("Load PIN codes for one or more cities from the postal dataset, then tick the ones to monitor. "
                      "Postal PIN codes are not all Blinkit-serviceable: serviceability is verified during extraction.")
        note.setWordWrap(True)
        note.setObjectName("Muted")
        cl.addWidget(note)
        row = QHBoxLayout()
        self.city_input = QLineEdit()
        self.city_input.setPlaceholderText("City or district, e.g. New Delhi; Bengaluru; Mumbai")
        row.addWidget(self.city_input, 1)
        b = QPushButton("Load PIN codes")
        b.clicked.connect(self._load_city)
        row.addWidget(b)
        cl.addLayout(row)
        self.city_list = QTableWidget(0, 5)
        self.city_list.setHorizontalHeaderLabels(["PIN", "City", "Area / locality", "District", "State"])
        self.city_list.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.city_list.verticalHeader().setVisible(False)
        self.city_list.setSelectionBehavior(QAbstractItemView.SelectRows)
        cl.addWidget(self.city_list, 1)
        row = QHBoxLayout()
        b = QPushButton("Select all")
        b.clicked.connect(lambda: self._check_all(True))
        row.addWidget(b)
        b = QPushButton("Clear")
        b.clicked.connect(lambda: self._check_all(False))
        row.addWidget(b)
        row.addStretch(1)
        b = QPushButton("Add ticked PINs →")
        b.setObjectName("Primary")
        b.clicked.connect(self._add_city_pins)
        row.addWidget(b)
        cl.addLayout(row)
        self.city_status = QLabel()
        self.city_status.setObjectName("Muted")
        cl.addWidget(self.city_status)
        left.addTab(cw, "City Selection")

        # ---------- right: execution
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(8, 0, 0, 0)
        ctrl = Card("Execution")
        btns = QGridLayout()
        self.b_start = QPushButton("▶  Start Extraction")
        self.b_start.setObjectName("Primary")
        self.b_pause = QPushButton("⏸  Pause")
        self.b_resume = QPushButton("⏯  Resume")
        self.b_stop = QPushButton("⏹  Stop")
        self.b_stop.setObjectName("Danger")
        self.b_retry = QPushButton("↻  Retry Failed Tasks")
        self.b_clear = QPushButton("Clear Current Session")
        self.b_continue = QPushButton("Continue interrupted session")
        self.b_har = QPushButton("Import HAR (alternative source)…")
        self.b_har.setObjectName("Accent")
        for i, b in enumerate([self.b_start, self.b_pause, self.b_resume, self.b_stop, self.b_retry, self.b_clear,
                               self.b_continue, self.b_har]):
            btns.addWidget(b, i // 2, i % 2)
        ctrl.lay.addLayout(btns)
        self.b_start.clicked.connect(self._start)
        self.b_pause.clicked.connect(ctx.controller.pause)
        self.b_resume.clicked.connect(ctx.controller.resume)
        self.b_stop.clicked.connect(self._stop)
        self.b_retry.clicked.connect(self._retry)
        self.b_clear.clicked.connect(self._clear)
        self.b_continue.clicked.connect(self._continue)
        self.b_har.clicked.connect(self._import_har)

        self.progress = QProgressBar()
        self.progress.setFormat("%v / %m tasks  (%p%)")
        ctrl.lay.addWidget(self.progress)
        g = QGridLayout()
        self.stat = {}
        for i, (k, label) in enumerate([("pin", "Current PIN"), ("keyword", "Current keyword"), ("product", "Current product"),
                                        ("total", "Total tasks"), ("done", "Completed"), ("failed", "Failed"),
                                        ("products", "Products extracted"), ("elapsed", "Elapsed"), ("eta", "Est. remaining")]):
            l = QLabel(label)
            l.setObjectName("Muted")
            v = QLabel("—")
            v.setStyleSheet("font-weight:600;")
            v.setTextInteractionFlags(Qt.TextSelectableByMouse)
            g.addWidget(l, i // 3 * 2, i % 3)
            g.addWidget(v, i // 3 * 2 + 1, i % 3)
            self.stat[k] = v
        ctrl.lay.addLayout(g)
        self.state_label = QLabel("Engine idle")
        self.state_label.setObjectName("Muted")
        ctrl.lay.addWidget(self.state_label)
        rl.addWidget(ctrl)

        logc = Card("Live execution log")
        self.log = QTextEdit()
        self.log.setReadOnly(True)
        self.log.setStyleSheet("font-family: Consolas, monospace; font-size: 9pt;")
        logc.lay.addWidget(self.log)
        rl.addWidget(logc, 1)
        split.addWidget(right)
        split.setSizes([520, 640])

        self.current_session = None
        self._last_progress = 0.0
        ctx.bus.engine_event.connect(self._on_event)
        ctx.bus.project_changed.connect(lambda *_: self.refresh())
        self._update_buttons()

    # ------------------------------------------------------------ project
    def refresh(self):
        self.project_box.blockSignals(True)
        self.project_box.clear()
        for p in self.ctx.db.projects():
            self.project_box.addItem(p["name"], p["id"])
        i = self.project_box.findData(self.ctx.project_id)
        self.project_box.setCurrentIndex(max(0, i))
        self.project_box.blockSignals(False)
        p = self.ctx.project
        if p and not self.kw_text.toPlainText().strip() and not self.pin_text.toPlainText().strip():
            self.kw_text.setPlainText("\n".join(json.loads(p["keywords_json"] or "[]")))
            self.pin_text.setPlainText("\n".join(json.loads(p["pins_json"] or "[]")))
            negs = json.loads(p["negatives_json"] or "{}")
            self.neg_text.setPlainText("\n".join(f"{k}: {', '.join(v)}" for k, v in negs.items()))
        self.kw_lists.clear()
        for r in self.ctx.db.keyword_lists(self.ctx.project_id):
            self.kw_lists.addItem(f"{r['group_name'] + ' / ' if r['group_name'] else ''}{r['name']}", r["keywords_json"])
        self._update_buttons()

    def _project_selected(self, i):
        pid = self.project_box.itemData(i)
        if pid and pid != self.ctx.project_id:
            self.kw_text.clear()
            self.pin_text.clear()
            self.neg_text.clear()
            self.current_session = None
            self.ctx.set_project(pid)

    def _new_project(self):
        name, ok = QInputDialog.getText(self, "New project", "Project name (e.g. Healthcare Products):")
        if ok and name.strip():
            try:
                pid = self.ctx.db.create_project(name.strip())
            except Exception as e:
                QMessageBox.warning(self, "Project", f"Could not create project: {e}")
                return
            self.kw_text.clear()
            self.pin_text.clear()
            self.ctx.set_project(pid)

    def _negatives(self) -> dict:
        out = {}
        for line in self.neg_text.toPlainText().splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                words = [w.strip() for w in v.split(",") if w.strip()]
                if k.strip() and words:
                    out[k.strip().lower()] = words
        return out

    def _save_config(self):
        kws = parse_keywords(split_entries(self.kw_text.toPlainText())).valid
        pins = parse_pins(split_entries(self.pin_text.toPlainText())).valid
        self.ctx.db.save_project_config(self.ctx.project_id, kws, pins, self._negatives())
        self.ctx.bus.notify.emit("Configuration saved", f"{len(kws)} keywords and {len(pins)} PIN codes saved to project.")

    # ------------------------------------------------------------ keywords
    def _check_keywords(self):
        r = parse_keywords(split_entries(self.kw_text.toPlainText()))
        msg = f"{len(r.valid)} unique keyword(s)."
        if r.duplicates:
            msg += f"  Duplicates removed: {', '.join(r.duplicates)}."
        if r.invalid:
            msg += f"  Invalid: {', '.join(v for v, _ in r.invalid)}."
        self.kw_text.setPlainText("\n".join(r.valid))
        self.kw_status.setText(msg)
        return r

    def _import_keywords(self):
        f, _ = QFileDialog.getOpenFileName(self, "Import keywords", "", "Spreadsheets (*.csv *.xlsx *.txt)")
        if not f:
            return
        try:
            vals = read_tabular_file(f, "keyword")
        except Exception as e:
            QMessageBox.warning(self, "Import", str(e))
            return
        existing = split_entries(self.kw_text.toPlainText())
        self.kw_text.setPlainText("\n".join(existing + vals))
        self._check_keywords()

    def _save_kw_list(self):
        r = self._check_keywords()
        if not r.valid:
            return
        name, ok = QInputDialog.getText(self, "Save keyword list", "List name:")
        if not ok or not name.strip():
            return
        group, _ = QInputDialog.getText(self, "Keyword group", "Group / category (optional):")
        self.ctx.db.save_keyword_list(self.ctx.project_id, name.strip(), group.strip(), r.valid)
        self.refresh()

    def _load_kw_list(self):
        data = self.kw_lists.currentData()
        if data:
            self.kw_text.setPlainText("\n".join(json.loads(data)))
            self._check_keywords()

    # ------------------------------------------------------------ PINs
    def _import_pins(self):
        f, _ = QFileDialog.getOpenFileName(self, "Import PIN codes", "", "Spreadsheets (*.csv *.xlsx *.txt)")
        if not f:
            return
        try:
            vals = read_tabular_file(f, "pin")
        except Exception as e:
            QMessageBox.warning(self, "Import", str(e))
            return
        self.pin_text.setPlainText("\n".join(split_entries(self.pin_text.toPlainText()) + vals))
        self._validate_pins()

    def _validate_pins(self):
        r = parse_pins(split_entries(self.pin_text.toPlainText()))
        self.pin_text.setPlainText("\n".join(r.valid))
        msg = f"{len(r.valid)} valid PIN(s)."
        if r.duplicates:
            msg += f"  Duplicates removed: {', '.join(sorted(set(r.duplicates)))}."
        if r.invalid:
            msg += "  ⚠ Invalid: " + "; ".join(f"{v} ({why})" for v, why in r.invalid)
        self.pin_status.setText(msg + "  Resolving postal locations…")
        self.pin_table.setRowCount(0)

        def work(pins):
            return [self.ctx.resolver.resolve(p) for p in pins]

        def done(infos):
            self.pin_table.setRowCount(len(infos))
            bad = 0
            for i, info in enumerate(infos):
                status = {True: "Valid", False: "Invalid PIN", None: "Unknown (lookup unavailable)"}[info.postal_valid]
                bad += info.postal_valid is False
                vals = [info.pin, status, ", ".join(info.localities[:4]) or info.area, info.city, info.district, info.state]
                for j, v in enumerate(vals):
                    it = QTableWidgetItem(v)
                    if j == 1:
                        it.setForeground(QColor(theme.GREEN if info.postal_valid else theme.RED if info.postal_valid is False else theme.ORANGE))
                        it.setToolTip(info.source)
                    self.pin_table.setItem(i, j, it)
            self.pin_status.setText(msg + f"  Postal check done ({bad} invalid). Blinkit serviceability is verified during extraction.")
        run_bg(work, r.valid, on_done=done, on_error=lambda e: self.pin_status.setText(msg + f"  Lookup error: {e}"))
        return r

    def _load_city(self):
        cities = [c.strip() for c in self.city_input.text().replace(";", ",").split(",") if c.strip()]
        if not cities:
            return
        self.city_status.setText("Loading…")

        def work():
            out = []
            for c in cities:
                out.extend(self.ctx.resolver.pins_for_city(c))
            return out

        def done(rows):
            self.city_list.setRowCount(len(rows))
            for i, r in enumerate(rows):
                for j, v in enumerate([r["pin"], r["city"], r["area"], r["district"], r["state"]]):
                    it = QTableWidgetItem(v)
                    if j == 0:
                        it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
                        it.setCheckState(Qt.Unchecked)
                    self.city_list.setItem(i, j, it)
            src = "local India Post directory" if self.ctx.resolver.directory_size() else "postal API"
            self.city_status.setText(f"{len(rows)} PIN code(s) found via {src}." if rows else
                                     "No PIN codes found. Import the India Post directory (PIN Code Intelligence) or check the spelling.")
        run_bg(work, on_done=done, on_error=lambda e: self.city_status.setText(f"Error: {e}"))

    def _check_all(self, on):
        for i in range(self.city_list.rowCount()):
            self.city_list.item(i, 0).setCheckState(Qt.Checked if on else Qt.Unchecked)

    def _add_city_pins(self):
        pins = [self.city_list.item(i, 0).text() for i in range(self.city_list.rowCount())
                if self.city_list.item(i, 0).checkState() == Qt.Checked]
        if pins:
            self.pin_text.setPlainText("\n".join(split_entries(self.pin_text.toPlainText()) + pins))
            self._validate_pins()

    # ------------------------------------------------------------ execution
    def _start(self):
        kws = parse_keywords(split_entries(self.kw_text.toPlainText())).valid
        pr = parse_pins(split_entries(self.pin_text.toPlainText()))
        if not kws or not pr.valid:
            QMessageBox.information(self, "Extraction", "Enter at least one keyword and one valid PIN code.")
            return
        if pr.invalid:
            QMessageBox.warning(self, "Extraction", "Invalid PIN codes were removed: " + ", ".join(v for v, _ in pr.invalid))
        n = len(kws) * len(pr.valid)
        est = n * (self.ctx.settings.request_delay_sec + 8) / max(1, self.ctx.settings.concurrency) / 60
        if n > 50 and QMessageBox.question(self, "Large extraction",
                                           f"{n} tasks (≈{est:.0f} min at the safe request rate). Continue?") != QMessageBox.Yes:
            return
        self.ctx.db.save_project_config(self.ctx.project_id, kws, pr.valid, self._negatives())
        self.log.clear()
        try:
            self.current_session = self.ctx.controller.start(self.ctx.project_id, kws, pr.valid)
        except RuntimeError as e:
            QMessageBox.warning(self, "Extraction", str(e))
            return
        self.progress.setMaximum(n)
        self.progress.setValue(0)
        self._update_buttons()

    def _stop(self):
        self.ctx.controller.stop()
        self._append("Stop requested: no new tasks will start; the active task will finish and be saved.", "WARN")

    def _retry(self):
        sid = self.current_session or self._latest_session()
        if not sid:
            return
        n = self.ctx.controller.retry_failed(sid)
        self._append(f"{n} failed task(s) queued for retry in session #{sid}.", "INFO")
        self.current_session = sid
        self._update_buttons()

    def _continue(self):
        rs = self.ctx.db.resumable_sessions(self.ctx.project_id)
        if not rs:
            QMessageBox.information(self, "Continue", "No interrupted or stopped session with pending tasks.")
            return
        sid = rs[0]["id"]
        self.current_session = sid
        c = self.ctx.db.task_counts(sid)
        self.progress.setMaximum(sum(c.values()))
        self.ctx.controller.resume_session(sid)
        self._update_buttons()

    def _clear(self):
        if self.ctx.controller.is_running:
            QMessageBox.information(self, "Clear", "Stop the running extraction first.")
            return
        self.current_session = None
        self.log.clear()
        self.progress.setValue(0)
        for v in self.stat.values():
            v.setText("—")
        self.state_label.setText("Session view cleared (saved results are kept in history).")
        self._update_buttons()

    def _latest_session(self):
        r = self.ctx.db.one("SELECT id FROM sessions WHERE project_id=? ORDER BY id DESC LIMIT 1", (self.ctx.project_id,))
        return r["id"] if r else None

    def _import_har(self):
        f, _ = QFileDialog.getOpenFileName(self, "Import HAR saved from your browser", "", "HAR files (*.har *.json)")
        if not f:
            return
        pin, ok = QInputDialog.getText(self, "Delivery PIN code",
                                       "Which PIN code was selected on Blinkit when you recorded this HAR?")
        if not ok:
            return

        def done(res):
            sid, counts = res
            self._append(f"HAR import created session #{sid}: " + ", ".join(f"'{k}': {v} products" for k, v in counts.items()), "INFO")
            self.ctx.bus.data_changed.emit()
        run_bg(import_har, self.ctx.db, f, self.ctx.project_id, pin.strip(), self.ctx.resolver,
               self.ctx.settings.relevance_threshold, on_done=done,
               on_error=lambda e: QMessageBox.warning(self, "HAR import", e))

    def _update_buttons(self):
        running = self.ctx.controller.is_running
        paused = self.ctx.controller.state == "paused"
        self.b_start.setEnabled(not running)
        self.b_pause.setEnabled(running and not paused)
        self.b_resume.setEnabled(running and paused)
        self.b_stop.setEnabled(running)
        self.b_retry.setEnabled(not running)
        self.b_clear.setEnabled(not running)
        self.b_continue.setEnabled(not running and bool(self.ctx.db.resumable_sessions(self.ctx.project_id)))
        self.b_har.setEnabled(not running)

    def _append(self, msg, level="INFO", at=None):
        color = {"ERROR": theme.RED, "WARN": theme.ORANGE, "DEBUG": theme.GREY}.get(level, theme.TEXT)
        cur = self.log.textCursor()
        cur.movePosition(QTextCursor.End)
        fmt = QTextCharFormat()
        fmt.setForeground(QColor(color))
        cur.insertText(f"[{(at or time.strftime('%H:%M:%S'))[-8:]}] {level:<5} {msg}\n", fmt)
        self.log.setTextCursor(cur)
        self.log.ensureCursorVisible()

    def _on_event(self, e):
        t = e.get("type")
        if t == "log":
            if e["level"] != "DEBUG" or self.ctx.settings.debug_mode:
                self._append(e["message"], e["level"], e.get("at"))
        elif t == "progress":
            self.progress.setMaximum(max(1, e["total"]))
            self.progress.setValue(e["done"] + e["failed"])
            for k in ("pin", "keyword", "product"):
                self.stat[k].setText((e.get(k) or "—")[:60])
            self.stat["total"].setText(str(e["total"]))
            self.stat["done"].setText(str(e["done"]))
            self.stat["failed"].setText(str(e["failed"]))
            self.stat["products"].setText(str(e["products"]))
            self.stat["elapsed"].setText(_fmt_secs(e["elapsed"]))
            self.stat["eta"].setText(_fmt_secs(e["eta"]))
        elif t == "state":
            self.state_label.setText({"running": "Engine running", "paused": "Paused — active task completes, no new task starts",
                                      "stopping": "Stopping — finishing the active task…", "idle": "Engine idle"}.get(e["state"], e["state"]))
            if e.get("session_id"):
                self.current_session = e["session_id"]
            self._update_buttons()
        elif t == "finished":
            c = e["counts"]
            self._append(f"Session #{e['session_id']} {e['status'].replace('_', ' ')} — done {c.get('done', 0)}, "
                         f"failed {c.get('failed', 0)}, pending {c.get('pending', 0)}", "INFO")
            self._update_buttons()
