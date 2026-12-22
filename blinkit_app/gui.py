"""Main window: navigation, projects, the run controller, tray and scheduler."""
from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path

from PySide6.QtCore import QSettings, QStandardPaths, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QPalette
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (QApplication, QButtonGroup, QComboBox, QFileDialog, QFrame, QHBoxLayout, QInputDialog, QMainWindow, QMenu,
                               QMessageBox, QPushButton, QStackedWidget, QSystemTrayIcon, QVBoxLayout, QWidget)

from .db import DB, data_dir
from .models import now_iso, parse_keywords, parse_pins
from .pages_data import Alerts, Availability, Compare, Export, History, Products, Schedules, SettingsPage
from .pages_run import Dashboard, Extraction, Pins
from .service import Run
from .widgets import QSS, Job, app_icon, button, fill, label

APP = "Blinkit Data Extractor"
PAGES = [Dashboard, Extraction, Pins, Products, Compare, Availability, History, Alerts, Schedules, Export, SettingsPage]
DEFAULTS = {"workers": 2, "speed": "Normal", "background": True, "threshold": 70, "max_pages": 40, "attempts": 3, "notify": True, "tray": True,
            "out": "", "project": 1}


class Settings:
    def __init__(self):
        self.q = QSettings(str(data_dir() / "settings.ini"), QSettings.IniFormat)

    def get(self, k):
        return self.q.value(k, DEFAULTS[k])

    def on(self, k) -> bool:
        return str(self.get(k)).lower() == "true"

    def set(self, k, v):
        self.q.setValue(k, v)


class Runner(QThread):
    event = Signal(str, object)

    def __init__(self, make):
        super().__init__()
        self.task: Run = make(self.event.emit)
        self.engine = self.task.engine

    def run(self):
        t = self.task
        try:
            t.run()
        except Exception as e:  # noqa: BLE001 - finished checks are already stored
            self.event.emit("log", ("error", f"The run ended early: {e}"))
            if t.sid:
                t.db.end_session(t.sid, "Interrupted", str(e))


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.db, self.settings = DB(), Settings()
        self.runner: Runner | None = None
        self.closing = self.quitting = False
        pid = int(self.settings.get("project"))
        self.project = pid if self.db.one("SELECT 1 FROM projects WHERE id=?", pid) else self.db.one("SELECT MIN(id) id FROM projects")["id"]
        self.setWindowTitle(APP)
        self.setMinimumSize(1120, 680)
        self.resize(1360, 860)

        nav = QFrame(objectName="nav")
        nav.setFixedWidth(212)
        nl = QVBoxLayout(nav)
        nl.setContentsMargins(10, 16, 10, 12)
        nl.setSpacing(3)
        fill(nl, label("  Blinkit Extractor", "brand"), label("   Price, stock and delivery data"))
        nl.addSpacing(12)
        self.stack, self.pages, self.group = QStackedWidget(), {}, QButtonGroup(self)
        for cls in PAGES:
            b = QPushButton(cls.title, checkable=True)
            b.clicked.connect(lambda _=0, t=cls.title: self.go(t))
            self.group.addButton(b)
            nl.addWidget(b)
            p = cls(self)
            p.nav = b
            self.pages[cls.title] = p
            self.stack.addWidget(p)
        fill(nl, None, label("   Data stays on this PC"))

        top = QFrame(objectName="top")
        tl = QHBoxLayout(top)
        tl.setContentsMargins(18, 10, 18, 10)
        self.head, self.state = label("", "title"), label("Ready")
        self.halt = button("Stop", self.stop, "danger")
        self.halt.hide()
        self.combo = QComboBox()
        self.combo.setMinimumWidth(180)
        self.combo.currentIndexChanged.connect(self._switch)
        more = QPushButton("Manage")
        m = QMenu(more)
        m.addAction("New project…", self.new_project)
        m.addAction("Rename project…", self.rename_project)
        m.addAction("Delete project…", self.delete_project)
        more.setMenu(m)
        self.manage = more
        fill(tl, self.head, None, self.state, self.halt, label("   Project"), self.combo, more)
        body = QWidget()
        root = QHBoxLayout(body)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        right = QVBoxLayout()
        right.setSpacing(0)
        fill(right, top, (self.stack, 1))
        fill(root, nav, (right, 1))
        self.setCentralWidget(body)

        self.tray = QSystemTrayIcon(app_icon(), self)
        tm = QMenu(self)
        tm.addAction(f"Open {APP}", self.bring)
        tm.addAction("Quit", self.quit)
        self.tray.setContextMenu(tm)
        self.tray.setToolTip(APP)
        self.tray.activated.connect(lambda r: self.bring() if r != QSystemTrayIcon.Context else None)
        self.tray.messageClicked.connect(self.bring)
        self.tray.show()

        self._fill_projects()
        self.go("New Extraction" if not self.db.one("SELECT 1 FROM sessions") else "Dashboard")
        cut = self.db.one("SELECT id FROM sessions WHERE state='Interrupted' ORDER BY id DESC")
        if cut and self.db.open_tasks(cut["id"]):
            self.state.setText(f"Run {cut['id']} was interrupted: use Continue unfinished")
        self.timer = QTimer(self, interval=20000)
        self.timer.timeout.connect(self._schedule)
        self.timer.start()
        QTimer.singleShot(3000, self._schedule)

    # ---- navigation and projects
    @property
    def busy(self) -> bool:
        return self.runner is not None

    @property
    def run(self) -> Run:
        return self.runner.task

    def go(self, title):
        p = self.pages[title]
        self.stack.setCurrentWidget(p)
        p.nav.setChecked(True)
        self.head.setText(title)
        p.refresh()

    def data_changed(self):
        self.stack.currentWidget().refresh()

    def _fill_projects(self):
        self.combo.blockSignals(True)
        self.combo.clear()
        for p in self.db.q("SELECT id,name FROM projects ORDER BY name COLLATE NOCASE"):
            self.combo.addItem(p["name"], p["id"])
        self.combo.setCurrentIndex(self.combo.findData(self.project))
        self.combo.blockSignals(False)

    def reload_projects(self):
        """After a restore: the project may no longer exist."""
        if not self.db.one("SELECT 1 FROM projects WHERE id=?", self.project):
            self.project = self.db.one("SELECT MIN(id) id FROM projects")["id"]
        self._fill_projects()
        self.pages["New Extraction"].load_project()
        self.data_changed()

    def _open_project(self, pid):
        self.project = pid
        self.settings.set("project", pid)
        self._fill_projects()
        ex = self.pages["New Extraction"]
        ex.clear()
        ex.load_project()
        self.data_changed()

    def _switch(self):
        self.pages["New Extraction"].save_project()
        self._open_project(self.combo.currentData())

    def _name(self, title, old="") -> str:
        name, ok = QInputDialog.getText(self, title, "Project name:", text=old)
        name = " ".join(name.split())
        if ok and name and name != old and self.db.one("SELECT 1 FROM projects WHERE name=?", name):
            QMessageBox.warning(self, title, "A project with this name already exists.")
            return ""
        return name if ok else ""

    def new_project(self):
        name = self._name("New project")
        if name:
            self.pages["New Extraction"].save_project()
            self._open_project(self.db.x("INSERT INTO projects(name,created) VALUES(?,?)", name, now_iso()))
            self.go("New Extraction")

    def rename_project(self):
        name = self._name("Rename project", self.combo.currentText())
        if name:
            self.db.x("UPDATE projects SET name=? WHERE id=?", name, self.project)
            self._fill_projects()

    def delete_project(self):
        if self.combo.count() < 2:
            QMessageBox.information(self, "Delete project", "This is the only project, so it cannot be deleted.")
            return
        n = self.db.one("SELECT COUNT(*) n FROM sessions WHERE project_id=?", self.project)["n"]
        if QMessageBox.question(self, "Delete project", f"Delete “{self.combo.currentText()}” with its {n} run(s) and schedules?\nThis cannot be undone. "
                                "Excel reports already saved are kept.") != QMessageBox.Yes:
            return
        self.db.delete_project(self.project)
        self._open_project(self.db.one("SELECT MIN(id) id FROM projects")["id"])

    def project_inputs(self, pid) -> tuple[list[str], list[str]]:
        p = self.db.one("SELECT pins,keywords FROM projects WHERE id=?", pid)
        return parse_pins(p["pins"] or "")[0], parse_keywords(p["keywords"] or "")

    # ---- files
    def out_dir(self) -> Path:
        d = Path(self.settings.get("out") or Path(QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation)) / "Blinkit Reports")
        try:
            d.mkdir(parents=True, exist_ok=True)
        except OSError:  # e.g. an unplugged drive: still save somewhere
            d = data_dir() / "Reports"
            d.mkdir(exist_ok=True)
        return d

    def pick_out(self):
        d = QFileDialog.getExistingDirectory(self, "Save reports to", str(self.out_dir()))
        if d:
            self.settings.set("out", d)

    def open_out(self):
        self.open_path(self.out_dir())

    def open_path(self, path):
        if not path or not Path(path).exists():
            QMessageBox.information(self, "Not found", "There is no report for this run, or the file was moved.")
        elif not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            QMessageBox.information(self, "Open", f"No app is set up to open this file:\n{path}")

    def export(self, fn):
        self.state.setText("Exporting…")

        def done(path, err):
            self.state.setText("Export failed" if err else f"Saved {path.name}")
            if err:
                QMessageBox.warning(self, "Export", f"The export failed.\n{err}")
                return
            if self.stack.currentWidget() is self.pages["Export Center"]:
                self.data_changed()
            if QMessageBox.question(self, "Export", f"Saved:\n{path}\n\nOpen it now?") == QMessageBox.Yes:
                self.open_path(path)
        Job(fn, done)

    # ---- runs
    def start_run(self, sid, only=None, pins=None):
        if self.busy or (sid is None and not pins):
            return
        s = self.settings
        opts = {"workers": int(s.get("workers")), "speed": s.get("speed"), "background": s.on("background"), "threshold": int(s.get("threshold")),
                "max_pages": int(s.get("max_pages")), "attempts": int(s.get("attempts")), "out": self.out_dir()}
        self.runner = Runner(lambda emit: Run(self.db, emit, opts, sid, pins, only))
        self.runner.event.connect(self._event)
        self.runner.finished.connect(self._finished)
        self.combo.setEnabled(False)
        self.manage.setEnabled(False)
        self.halt.show()
        self.halt.setEnabled(True)
        self.state.setText("Running")
        self.pages["New Extraction"].began(self.runner.engine.total)
        self.data_changed()
        self.runner.start()

    def stop(self):
        self.halt.setEnabled(False)
        self.pages["New Extraction"].stop()

    def _event(self, kind, data):
        self.pages["New Extraction"].on_event(kind, data)
        if kind == "progress":
            self.state.setText(f"Running: {data[0]} of {data[1]}")
            if self.run.locate and self.stack.currentWidget() is self.pages[Pins.title]:
                self.data_changed()
        elif kind == "attention":
            self.bring()
            QApplication.alert(self)
            self.notify("Action needed", data, force=True)

    def _finished(self):
        t, self.runner = self.runner.task, None
        self.combo.setEnabled(True)
        self.manage.setEnabled(True)
        self.halt.hide()
        e = t.engine
        what = "Location check" if t.locate else f"Run {t.sid}"
        ended = "finished" if e.done >= e.total else "stopped"
        self.state.setText(f"{what} {ended}")
        self.pages["New Extraction"].ended(t)
        self.data_changed()
        if self.closing:
            self.closing = False
            QTimer.singleShot(0, self.quit if self.quitting else self.close)
            return
        QApplication.alert(self)
        if t.alerts:
            self.notify(f"{len(t.alerts)} alert(s)", "\n".join(t.alerts[:3]))
        elif not self.isActiveWindow():
            self.notify(f"{what} {ended}", f"{e.done} of {e.total} checks, {len(e.failures)} failed")

    def notify(self, title, text, force=False):
        if force or self.settings.on("notify"):
            self.tray.showMessage(title, text, app_icon(), 8000)

    def run_schedule(self, s):
        """Start a scheduled project. Always moves the next run on, so a bad project cannot loop."""
        self.db.ran(s)
        if s["project_id"] == self.project:
            self.pages["New Extraction"].save_project()
        pins, kws = self.project_inputs(s["project_id"])
        name = self.db.one("SELECT name FROM projects WHERE id=?", s["project_id"])["name"]
        if not pins or not kws:
            self.notify("Schedule skipped", f"“{name}” has no keywords or PIN codes.")
            return
        if s["project_id"] != self.project:  # show the project being run
            self.pages["New Extraction"].save_project()
            self._open_project(s["project_id"])
        self.start_run(self.db.new_session(s["project_id"], pins, kws))
        self.pages["New Extraction"].add_log("info", f"Scheduled run of “{name}”")

    def _schedule(self):
        if self.busy or QApplication.activeModalWidget():
            return
        s = self.db.due()
        if s:
            self.run_schedule(s)

    # ---- window
    def bring(self):
        self.setWindowState(self.windowState() & ~Qt.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()

    def quit(self):
        self.quitting = True
        self.close()

    def closeEvent(self, ev):
        self.pages["New Extraction"].save_project()
        stay = (not self.quitting and self.settings.on("tray") and QSystemTrayIcon.isSystemTrayAvailable()
                and self.db.one("SELECT 1 FROM schedules WHERE enabled=1"))
        if stay:
            ev.ignore()
            self.hide()
            self.notify("Still running", "Schedules continue in the system tray. Right-click the icon to quit.", force=True)
        elif self.busy:
            ev.ignore()  # closes itself once finished checks are saved
            if not self.closing:
                self.closing = self.quitting = True
                self.stop()
        else:
            ev.accept()
            self.tray.hide()
            QTimer.singleShot(0, QApplication.quit)


def style_app(app: QApplication):
    app.setStyle("Fusion")
    app.styleHints().setColorScheme(Qt.ColorScheme.Light)  # the design is light even when Windows is dark
    pal = app.palette()
    pal.setColor(QPalette.Button, QColor("white"))
    app.setPalette(pal)
    app.setStyleSheet(QSS)


def run_gui() -> int:
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    # One copy per data folder: a second launch brings the first one forward.
    key = "BlinkitDataExtractor-" + hashlib.sha256(str(data_dir()).casefold().encode()).hexdigest()[:16]
    other = QLocalSocket()
    other.connectToServer(key)
    if other.waitForConnected(400):
        return 0
    server = QLocalServer()
    server.setSocketOptions(QLocalServer.UserAccessOption)
    server.listen(key)
    style_app(app)
    app.setWindowIcon(app_icon())
    if os.name == "nt":
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("BlinkitDataExtractor")
    w = MainWindow()
    server.newConnection.connect(lambda: (server.nextPendingConnection(), w.bring()))
    w.show()
    return app.exec()
