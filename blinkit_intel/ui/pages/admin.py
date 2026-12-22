"""Scheduled Monitoring (schedules + alert rules), Export Center, Settings."""
from __future__ import annotations

import os
import shutil
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QDateTime, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDateTimeEdit, QDoubleSpinBox, QFileDialog, QFormLayout, QGroupBox,
                               QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QRadioButton, QScrollArea,
                               QSpinBox, QVBoxLayout, QWidget, QButtonGroup)

from ... import __version__
from ...alerts.engine import RULE_KINDS, add_rule
from ...analytics import engine as an
from ...config import app_data_dir
from ...db.database import Database
from ...reporting.excel import export_csv, generate_report, safe_filename
from ...scheduler import scheduler as sch
from ..context import run_bg
from ..widgets import Card, DataTable
from .analysis import _btn, page_layout


# =============================================================== Scheduled Monitoring
class MonitoringPage(QWidget):
    title = "Scheduled Monitoring"

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        lay = page_layout(self)
        note = QLabel("Scheduled jobs run <b>while Blinkit Intelligence Pro is open</b> (also when minimised to the system tray). "
                      "There is no background Windows service: if the application is closed, monitoring stops. "
                      "Overdue jobs run once at next launch. Each job re-runs the project's saved keywords and PIN codes "
                      "at the safe request rate.")
        note.setObjectName("Banner")
        note.setWordWrap(True)
        lay.addWidget(note)
        top = QHBoxLayout()
        g = QGroupBox("Schedule for current project")
        f = QFormLayout(g)
        self.interval = QComboBox()
        self.interval.addItems(list(sch.INTERVALS) + ["Custom"])
        self.custom = QSpinBox()
        self.custom.setRange(sch.MIN_CUSTOM_MINUTES, 60 * 24 * 30)
        self.custom.setValue(240)
        self.custom.setSuffix(" minutes")
        self.first = QDateTimeEdit(QDateTime.currentDateTime().addSecs(600))
        self.first.setCalendarPopup(True)
        self.first.setDisplayFormat("dd MMM yyyy HH:mm")
        self.enabled = QCheckBox("Enabled")
        self.enabled.setChecked(True)
        f.addRow("Frequency", self.interval)
        f.addRow("Custom interval", self.custom)
        f.addRow("First run", self.first)
        f.addRow("", self.enabled)
        row = QHBoxLayout()
        row.addWidget(_btn("Save schedule", self._save, "Primary"))
        row.addWidget(_btn("Run now", self._run_now))
        f.addRow(row)
        top.addWidget(g, 1)

        g2 = QGroupBox("Add alert rule")
        f2 = QFormLayout(g2)
        self.kind = QComboBox()
        for k, v in RULE_KINDS.items():
            self.kind.addItem(v, k)
        self.th = QDoubleSpinBox()
        self.th.setRange(0, 10000)
        self.th.setValue(10)
        self.r_pin = QLineEdit(placeholderText="optional, e.g. 110001")
        self.r_kw = QLineEdit(placeholderText="optional keyword")
        f2.addRow("Notify me when", self.kind)
        f2.addRow("Threshold (X)", self.th)
        f2.addRow("PIN code", self.r_pin)
        f2.addRow("Keyword", self.r_kw)
        f2.addRow(_btn("Add rule", self._add_rule, "Primary"))
        top.addWidget(g2, 1)
        lay.addLayout(top)

        c = Card("All schedules")
        self.sched = DataTable([("Project", "project", "text"), ("Frequency", "label", "text"), ("Enabled", "enabled", "bool"),
                                ("Next run", "next_run", "text"), ("Last run", "last_run", "text"),
                                ("Last session", "last_session_id", "int")])
        row = QHBoxLayout()
        row.addWidget(_btn("Enable selected", lambda: self._toggle(True)))
        row.addWidget(_btn("Disable selected", lambda: self._toggle(False)))
        row.addStretch(1)
        c.lay.addLayout(row)
        c.lay.addWidget(self.sched)
        lay.addWidget(c, 1)
        c2 = Card("Alert rules (current project)")
        self.rules = DataTable([("Rule", "label", "text"), ("Threshold", "threshold", "float"), ("PIN", "pin", "text"),
                                ("Keyword", "keyword", "text"), ("Enabled", "enabled", "bool"), ("Created", "created_at", "text")])
        row = QHBoxLayout()
        row.addWidget(_btn("Enable/disable selected", self._toggle_rule))
        row.addWidget(_btn("Delete selected", self._delete_rule))
        row.addStretch(1)
        c2.lay.addLayout(row)
        c2.lay.addWidget(self.rules)
        lay.addWidget(c2, 1)
        ctx.bus.data_changed.connect(self.refresh)
        ctx.bus.project_changed.connect(lambda *_: self.refresh())

    def refresh(self):
        db = self.ctx.db
        names = {p["id"]: p["name"] for p in db.projects()}
        self.sched.set_rows([{**dict(r), "project": names.get(r["project_id"], r["project_id"])} for r in db.q("SELECT * FROM schedules")])
        self.rules.set_rows([{**dict(r), "label": RULE_KINDS.get(r["kind"], r["kind"])} for r in
                             db.q("SELECT * FROM alert_rules WHERE project_id=?", (self.ctx.project_id,))])

    def _save(self):
        p = self.ctx.project
        if not p or p["keywords_json"] in ("[]", None) or p["pins_json"] in ("[]", None):
            QMessageBox.information(self, "Schedule", "Save keywords and PIN codes for this project first (New Extraction → Save configuration).")
            return
        label = self.interval.currentText()
        try:
            start = self.first.dateTime().toPython()
            sch.save_schedule(self.ctx.db, self.ctx.project_id, label, self.custom.value() if label == "Custom" else None,
                              self.enabled.isChecked(), start)
        except ValueError as e:
            QMessageBox.warning(self, "Schedule", str(e))
            return
        self.refresh()

    def _run_now(self):
        self.ctx.bus.notify.emit("Scheduler", "Starting the project's saved configuration now…")
        win = self.window()
        if hasattr(win, "run_project_job"):
            win.run_project_job(self.ctx.project_id, trigger="schedule")

    def _toggle(self, on):
        for r in self.sched.selected_rows():
            sch.set_enabled(self.ctx.db, r["project_id"], on)
        self.refresh()

    def _add_rule(self):
        add_rule(self.ctx.db, self.ctx.project_id, self.kind.currentData(), self.th.value(), self.r_pin.text(), self.r_kw.text())
        self.refresh()

    def _toggle_rule(self):
        for r in self.rules.selected_rows():
            self.ctx.db.exec("UPDATE alert_rules SET enabled=1-enabled WHERE id=?", (r["id"],))
        self.refresh()

    def _delete_rule(self):
        for r in self.rules.selected_rows():
            self.ctx.db.exec("DELETE FROM alert_rules WHERE id=?", (r["id"],))
        self.refresh()


# =============================================================== Export Center
class ExportPage(QWidget):
    title = "Export Center"

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        lay = page_layout(self)
        g = QGroupBox("What to export")
        f = QFormLayout(g)
        self.scope = QButtonGroup(self)
        box = QVBoxLayout()
        for i, t in enumerate(["Complete session", "Historical data (date range)", "Individual PIN code", "Individual keyword"]):
            rb = QRadioButton(t)
            self.scope.addButton(rb, i)
            box.addWidget(rb)
        self.scope.button(0).setChecked(True)
        f.addRow("Scope", box)
        self.sess = QComboBox()
        f.addRow("Session", self.sess)
        self.d_from = QDateTimeEdit(QDateTime.currentDateTime().addDays(-30))
        self.d_to = QDateTimeEdit(QDateTime.currentDateTime())
        for d in (self.d_from, self.d_to):
            d.setCalendarPopup(True)
            d.setDisplayFormat("dd MMM yyyy HH:mm")
        r = QHBoxLayout()
        r.addWidget(self.d_from)
        r.addWidget(QLabel("to"))
        r.addWidget(self.d_to)
        f.addRow("Date range", r)
        self.pin = QComboBox()
        self.kw = QComboBox()
        f.addRow("PIN code", self.pin)
        f.addRow("Keyword", self.kw)
        lay.addWidget(g)
        g2 = QGroupBox("Output")
        f2 = QFormLayout(g2)
        self.fmt = QComboBox()
        self.fmt.addItems(["Excel report (.xlsx, 9 sheets)", "CSV (.csv, 13 columns)"])
        f2.addRow("Format", self.fmt)
        r2 = QHBoxLayout()
        self.folder = QLineEdit()
        r2.addWidget(self.folder, 1)
        r2.addWidget(_btn("Browse…", self._browse))
        f2.addRow("Folder", r2)
        self.name = QLineEdit()
        self.name.setPlaceholderText("Blinkit_Report_<project>_<date>")
        f2.addRow("File name", self.name)
        lay.addWidget(g2)
        row = QHBoxLayout()
        self.go = _btn("Generate export", self._export, "Primary")
        row.addWidget(self.go)
        row.addWidget(_btn("Open output folder", lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(self.folder.text()))))
        row.addStretch(1)
        lay.addLayout(row)
        self.status = QLabel()
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        c = Card("Exports created in this run of the app")
        self.recent = DataTable([("Time", "time", "text"), ("File", "path", "text")])
        self.recent.doubleClicked.connect(lambda idx: QDesktopServices.openUrl(QUrl.fromLocalFile(self.recent.selected_rows()[0]["path"])))
        c.lay.addWidget(self.recent)
        lay.addWidget(c, 1)
        self.made = []
        ctx.bus.data_changed.connect(self.refresh)
        ctx.bus.project_changed.connect(lambda *_: self.refresh())

    def refresh(self):
        db, pid = self.ctx.db, self.ctx.project_id
        self.folder.setText(self.folder.text() or self.ctx.settings.output_dir)
        self.sess.clear()
        for s in db.sessions(pid, 200):
            self.sess.addItem(f"#{s['id']} · {s['started_at']} · {s['status']} · {s['trigger']}", s["id"])
        self.pin.clear()
        self.pin.addItems([r["pin"] for r in db.q("SELECT DISTINCT t.pin FROM tasks t JOIN sessions s ON s.id=t.session_id WHERE s.project_id=? ORDER BY t.pin", (pid,))])
        self.kw.clear()
        self.kw.addItems([r["keyword"] for r in db.q("SELECT DISTINCT t.keyword FROM tasks t JOIN sessions s ON s.id=t.session_id WHERE s.project_id=? ORDER BY lower(t.keyword)", (pid,))])

    def _browse(self):
        d = QFileDialog.getExistingDirectory(self, "Output folder", self.folder.text())
        if d:
            self.folder.setText(d)

    def _export(self):
        pid = self.ctx.project_id
        scope = self.scope.checkedId()
        kw = {}
        tag = ""
        if scope == 0:
            sid = self.sess.currentData()
            if not sid:
                self.status.setText("No session to export yet.")
                return
            kw["session_ids"] = [sid]
            tag = f"session{sid}"
        elif scope == 1:
            kw["since"] = self.d_from.dateTime().toString("yyyy-MM-dd HH:mm:ss")
            kw["until"] = self.d_to.dateTime().toString("yyyy-MM-dd HH:mm:ss")
            tag = "history"
        elif scope == 2:
            kw["pin"] = self.pin.currentText()
            tag = f"PIN{kw['pin']}"
        else:
            kw["keyword"] = self.kw.currentText()
            tag = safe_filename(kw["keyword"]).replace(" ", "_")
        excel = self.fmt.currentIndex() == 0
        ext = ".xlsx" if excel else ".csv"
        pname = safe_filename(self.ctx.project["name"]).replace(" ", "_")
        name = safe_filename(self.name.text().strip() or f"Blinkit_Report_{pname}_{tag}_{datetime.now():%Y%m%d_%H%M}")
        if not name.lower().endswith(ext):
            name += ext
        out = Path(self.folder.text() or self.ctx.settings.output_dir) / name
        self.go.setEnabled(False)
        self.status.setText("Generating…")
        fn = generate_report if excel else export_csv

        def done(p):
            self.go.setEnabled(True)
            self.status.setText(f"Saved: {p}")
            self.made.insert(0, {"time": datetime.now().strftime("%H:%M:%S"), "path": str(p)})
            self.recent.set_rows(self.made)
            self.ctx.bus.notify.emit("Export complete", str(p))

        def err(e):
            self.go.setEnabled(True)
            self.status.setText(f"Export failed: {e}")
        run_bg(fn, self.ctx.db, pid, out, on_done=done, on_error=err, **kw)


# =============================================================== Settings
class SettingsPage(QWidget):
    title = "Settings"

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        outer.addWidget(sc)
        body = QWidget()
        sc.setWidget(body)
        lay = page_layout(body)
        s = ctx.settings

        g = QGroupBox("General")
        f = QFormLayout(g)
        r = QHBoxLayout()
        self.out = QLineEdit(s.output_dir)
        r.addWidget(self.out, 1)
        r.addWidget(_btn("Browse…", lambda: self._pick(self.out)))
        f.addRow("Default output directory", r)
        self.threshold = QDoubleSpinBox()
        self.threshold.setRange(0, 100)
        self.threshold.setValue(s.relevance_threshold)
        self.threshold.setSuffix(" / 100")
        f.addRow("Relevance threshold", self.threshold)
        self.theme = QComboBox()
        self.theme.addItems(["light", "dark"])
        self.theme.setCurrentText(s.theme)
        f.addRow("Theme", self.theme)
        self.postal = QCheckBox("Use api.postalpincode.in when a PIN is not in the local directory")
        self.postal.setChecked(s.postal_api_enabled)
        f.addRow("Postal lookup", self.postal)
        lay.addWidget(g)

        g = QGroupBox("Notifications")
        f = QFormLayout(g)
        self.n_desk = QCheckBox("Desktop (system tray) notifications")
        self.n_desk.setChecked(s.desktop_notifications)
        self.n_app = QCheckBox("In-application alerts")
        self.n_app.setChecked(s.in_app_notifications)
        f.addRow(self.n_desk)
        f.addRow(self.n_app)
        lay.addWidget(g)

        g = QGroupBox("Execution (safe defaults — advanced)")
        f = QFormLayout(g)
        info = QLabel("Defaults are intentionally gentle on Blinkit: 1 browser, ≥ 4 s between page loads. "
                      "Hard limits: concurrency ≤ 3, delay ≥ 2 s, retries ≤ 5.")
        info.setWordWrap(True)
        info.setObjectName("Muted")
        f.addRow(info)
        self.conc = QSpinBox()
        self.conc.setRange(1, 3)
        self.conc.setValue(s.concurrency)
        self.delay = QDoubleSpinBox()
        self.delay.setRange(2, 120)
        self.delay.setValue(s.request_delay_sec)
        self.delay.setSuffix(" s")
        self.retries = QSpinBox()
        self.retries.setRange(0, 5)
        self.retries.setValue(s.retry_attempts)
        self.backoff = QDoubleSpinBox()
        self.backoff.setRange(1, 120)
        self.backoff.setValue(s.backoff_base_sec)
        self.backoff.setSuffix(" s (doubles each retry)")
        self.timeout = QSpinBox()
        self.timeout.setRange(10, 120)
        self.timeout.setValue(s.page_timeout_sec)
        self.timeout.setSuffix(" s")
        self.scrolls = QSpinBox()
        self.scrolls.setRange(0, 20)
        self.scrolls.setValue(s.max_scrolls)
        self.headless = QCheckBox("Run the browser hidden (headless)")
        self.headless.setChecked(s.headless)
        for label, w in [("Concurrency (PIN workers)", self.conc), ("Request delay", self.delay), ("Retry attempts", self.retries),
                         ("Backoff base", self.backoff), ("Page timeout", self.timeout), ("Max lazy-load scrolls", self.scrolls),
                         ("Browser", self.headless)]:
            f.addRow(label, w)
        lay.addWidget(g)

        g = QGroupBox("Data & diagnostics")
        f = QFormLayout(g)
        r = QHBoxLayout()
        self.dbp = QLineEdit(s.database_path or str(s.db_path()))
        r.addWidget(self.dbp, 1)
        r.addWidget(_btn("Change…", self._pick_db))
        f.addRow("Database location (restart to apply)", r)
        r = QHBoxLayout()
        r.addWidget(_btn("Back up database…", self._backup))
        r.addWidget(_btn("Restore from backup…", self._restore))
        r.addWidget(_btn("Export logs…", self._export_logs))
        r.addStretch(1)
        f.addRow(r)
        self.debug = QCheckBox("Debug mode (verbose execution log)")
        self.debug.setChecked(s.debug_mode)
        f.addRow(self.debug)
        f.addRow("Application version", QLabel(f"Blinkit Intelligence Pro {__version__}"))
        f.addRow("Data folder", QLabel(str(app_data_dir())))
        lay.addWidget(g)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(_btn("Save settings", self._save, "Primary"))
        lay.addLayout(row)
        lay.addStretch(1)

    def refresh(self):
        pass

    def _pick(self, le):
        d = QFileDialog.getExistingDirectory(self, "Folder", le.text())
        if d:
            le.setText(d)

    def _pick_db(self):
        f, _ = QFileDialog.getSaveFileName(self, "Database file", self.dbp.text(), "SQLite (*.db)")
        if f:
            self.dbp.setText(f)

    def _save(self):
        s = self.ctx.settings
        if self.ctx.controller.is_running and (self.conc.value() != s.concurrency or self.headless.isChecked() != s.headless):
            QMessageBox.information(self, "Settings", "Browser and concurrency changes apply to the next extraction.")
        s.output_dir = self.out.text().strip() or s.output_dir
        s.relevance_threshold = self.threshold.value()
        s.theme = self.theme.currentText()
        s.postal_api_enabled = self.postal.isChecked()
        s.desktop_notifications = self.n_desk.isChecked()
        s.in_app_notifications = self.n_app.isChecked()
        s.concurrency, s.request_delay_sec, s.retry_attempts = self.conc.value(), self.delay.value(), self.retries.value()
        s.backoff_base_sec, s.page_timeout_sec, s.max_scrolls = self.backoff.value(), self.timeout.value(), self.scrolls.value()
        s.headless = self.headless.isChecked()
        s.debug_mode = self.debug.isChecked()
        newdb = self.dbp.text().strip()
        s.database_path = "" if newdb == str(app_data_dir() / "blinkit_intel.db") else newdb
        self.ctx.save_settings()
        win = self.window()
        if hasattr(win, "apply_theme"):
            win.apply_theme()
        self.ctx.bus.notify.emit("Settings saved", "New values apply to the next extraction.")

    def _backup(self):
        f, _ = QFileDialog.getSaveFileName(self, "Back up database",
                                           str(Path.home() / f"blinkit_intel_backup_{datetime.now():%Y%m%d_%H%M}.db"), "SQLite (*.db)")
        if f:
            self.ctx.db.backup(f)
            self.ctx.bus.notify.emit("Backup complete", f)

    def _restore(self):
        if self.ctx.controller.is_running:
            QMessageBox.information(self, "Restore", "Stop the running extraction first.")
            return
        f, _ = QFileDialog.getOpenFileName(self, "Restore database", str(Path.home()), "SQLite (*.db)")
        if not f or QMessageBox.question(self, "Restore", "Replace ALL current data with this backup? "
                                         "A safety copy of the current database is saved first.") != QMessageBox.Yes:
            return
        live = self.ctx.settings.db_path()
        safety = live.with_name(f"before_restore_{datetime.now():%Y%m%d_%H%M%S}.db")
        self.ctx.db.backup(safety)
        self.ctx.db.close()
        try:
            Database.restore(f, live)
            for ext in ("-wal", "-shm"):
                p = Path(str(live) + ext)
                if p.exists():
                    p.unlink()
        except Exception as e:
            QMessageBox.warning(self, "Restore", f"Restore failed, current data kept: {e}")
        QMessageBox.information(self, "Restore", f"Done (safety copy: {safety.name}). The application will now close; please start it again.")
        self.window().force_quit()

    def _export_logs(self):
        f, _ = QFileDialog.getSaveFileName(self, "Export logs", str(Path.home() / f"blinkit_intel_logs_{datetime.now():%Y%m%d_%H%M}.txt"), "Text (*.txt)")
        if not f:
            return
        with open(f, "w", encoding="utf-8") as out:
            logf = app_data_dir() / "app.log"
            if logf.exists():
                out.write("=== app.log ===\n" + logf.read_text(encoding="utf-8", errors="replace") + "\n")
            out.write("=== execution log (last 5000) ===\n")
            for r in reversed(self.ctx.db.q("SELECT * FROM exec_log ORDER BY id DESC LIMIT 5000")):
                out.write(f"{r['at']} [{r['level']}] session {r['session_id']}: {r['message']}\n")
            out.write("=== errors ===\n")
            for r in self.ctx.db.q("SELECT * FROM errors ORDER BY id"):
                out.write(f"{r['at']} session {r['session_id']} {r['pin']} '{r['keyword']}' {r['kind']}: {r['message']}\n")
        self.ctx.bus.notify.emit("Logs exported", f)
