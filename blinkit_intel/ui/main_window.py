from __future__ import annotations

import json
import logging
from datetime import datetime

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (QApplication, QButtonGroup, QHBoxLayout, QLabel, QMainWindow, QMenu, QMessageBox,
                               QPushButton, QStackedWidget, QSystemTrayIcon, QToolButton, QVBoxLayout, QWidget)

from .. import __app_name__, __version__
from ..scheduler import scheduler as sch
from . import theme
from .context import AppContext
from .pages.admin import ExportPage, MonitoringPage, SettingsPage
from .pages.analysis import AvailabilityPage, ComparisonPage, HistoryPage, PinPage, ProductPage
from .pages.dashboard import DashboardPage
from .pages.extraction import ExtractionPage
from .widgets import fade_in

log = logging.getLogger("bip")

NAV = [("Dashboard", "🏠"), ("New Extraction", "⚡"), ("Product Intelligence", "📦"), ("PIN Code Intelligence", "📍"),
       ("Price Comparison", "⚖"), ("Availability Tracker", "🟢"), ("Historical Reports", "📈"),
       ("Scheduled Monitoring", "⏰"), ("Export Center", "📤"), ("Settings", "⚙")]


def app_icon() -> QIcon:
    pm = QPixmap(256, 256)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QColor(theme.GREEN))
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(8, 8, 240, 240, 56, 56)
    p.setBrush(QColor(theme.YELLOW))
    p.drawEllipse(150, 40, 66, 66)
    f = QFont("Segoe UI", 120)
    f.setBold(True)
    p.setFont(f)
    p.setPen(QColor("white"))
    p.drawText(pm.rect().adjusted(0, 18, -20, 0), Qt.AlignCenter, "b")
    p.end()
    return QIcon(pm)


class MainWindow(QMainWindow):
    def __init__(self, ctx: AppContext):
        super().__init__()
        self.ctx = ctx
        self._quitting = False
        self.notifications: list[tuple[str, str, str]] = []
        self.setWindowTitle(f"{__app_name__} {__version__}")
        self.setWindowIcon(app_icon())
        self.resize(1440, 900)
        self.setMinimumSize(1100, 700)

        central = QWidget()
        self.setCentralWidget(central)
        h = QHBoxLayout(central)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)

        # sidebar
        side = QWidget()
        side.setObjectName("Sidebar")
        side.setFixedWidth(238)
        sl = QVBoxLayout(side)
        sl.setContentsMargins(0, 0, 0, 12)
        sl.setSpacing(2)
        logo = QLabel("<span style='color:#F8CB46'>◆</span> Intelligence Pro")
        logo.setTextFormat(Qt.RichText)
        logo.setObjectName("Logo")
        sl.addWidget(logo)
        sub = QLabel("BLINKIT MARKET INTELLIGENCE")
        sub.setObjectName("LogoSub")
        sl.addWidget(sub)
        self.nav = QButtonGroup(self)
        self.nav.setExclusive(True)
        for i, (name, icon) in enumerate(NAV):
            b = QPushButton(f"{icon}   {name}")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            self.nav.addButton(b, i)
            sl.addWidget(b)
        sl.addStretch(1)
        disclaimer = QLabel("Independent tool · not affiliated with Blinkit")
        disclaimer.setStyleSheet("color:#8FBF9B; font-size:8pt; padding: 0 18px;")
        disclaimer.setWordWrap(True)
        sl.addWidget(disclaimer)
        h.addWidget(side)

        # main column
        col = QWidget()
        col.setObjectName("Content")
        v = QVBoxLayout(col)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        top = QWidget()
        top.setObjectName("TopBar")
        top.setFixedHeight(64)
        tl = QHBoxLayout(top)
        tl.setContentsMargins(24, 8, 16, 8)
        self.page_title = QLabel("Dashboard")
        self.page_title.setObjectName("PageTitle")
        tl.addWidget(self.page_title)
        tl.addSpacing(18)
        self.project_label = QLabel()
        self.project_label.setStyleSheet(f"background:#EAF6ED; color:{theme.DARK_GREEN}; border-radius:10px; padding:4px 10px; font-weight:600;")
        tl.addWidget(self.project_label)
        tl.addStretch(1)
        self.engine = QLabel()
        tl.addWidget(self.engine)
        tl.addSpacing(10)
        self.sync = QLabel("Last sync: —")
        self.sync.setObjectName("Muted")
        tl.addWidget(self.sync)
        tl.addSpacing(10)
        self.bell = QToolButton()
        self.bell.setText("🔔")
        self.bell.setPopupMode(QToolButton.InstantPopup)
        self.bell.setStyleSheet("QToolButton{border:none; font-size:15pt; padding:4px;} QToolButton::menu-indicator{image:none;}")
        self.bell_menu = QMenu(self)
        self.bell.setMenu(self.bell_menu)
        self.bell_menu.aboutToShow.connect(self._fill_bell)
        tl.addWidget(self.bell)
        gear = QToolButton()
        gear.setText("⚙")
        gear.setStyleSheet("QToolButton{border:none; font-size:15pt; padding:4px;}")
        gear.clicked.connect(lambda: self.nav.button(9).click())
        tl.addWidget(gear)
        prof = QLabel("👤 Local workspace")
        prof.setObjectName("Muted")
        prof.setToolTip("Data is stored only on this computer. No account or login is used.")
        tl.addWidget(prof)
        v.addWidget(top)
        self.stack = QStackedWidget()
        v.addWidget(self.stack, 1)
        h.addWidget(col, 1)

        self.pages = [DashboardPage(ctx), ExtractionPage(ctx), ProductPage(ctx), PinPage(ctx), ComparisonPage(ctx),
                      AvailabilityPage(ctx), HistoryPage(ctx), MonitoringPage(ctx), ExportPage(ctx), SettingsPage(ctx)]
        for p in self.pages:
            self.stack.addWidget(p)
        self.nav.idClicked.connect(self.show_page)

        # tray
        self.tray = QSystemTrayIcon(app_icon(), self)
        m = QMenu()
        a = QAction("Open", self)
        a.triggered.connect(self._restore_from_tray)
        m.addAction(a)
        a = QAction("Quit", self)
        a.triggered.connect(self.force_quit)
        m.addAction(a)
        self.tray.setContextMenu(m)
        self.tray.activated.connect(lambda r: r == QSystemTrayIcon.Trigger and self._restore_from_tray())
        self.tray.setToolTip(__app_name__)
        self.tray.show()

        ctx.bus.engine_event.connect(self._engine_event)
        ctx.bus.notify.connect(self.notify)
        ctx.bus.project_changed.connect(lambda *_: self._update_header())

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._scheduler_tick)
        self.timer.start(30_000)
        QTimer.singleShot(4000, self._startup_checks)

        self.apply_theme()
        self._update_header()
        self.nav.button(0).setChecked(True)
        self.show_page(0)

    # ------------------------------------------------------------ navigation & header
    def show_page(self, i: int):
        self.stack.setCurrentIndex(i)
        self.page_title.setText(NAV[i][0])
        p = self.pages[i]
        try:
            p.refresh()
        except Exception as e:
            log.exception("refresh failed")
            self.notify("Display error", str(e))
        fade_in(self.page_title)

    def apply_theme(self):
        QApplication.instance().setStyleSheet(theme.stylesheet(self.ctx.settings.theme))

    def _update_header(self):
        p = self.ctx.project
        self.project_label.setText(f"📁 {p['name'] if p else '—'}")
        st = self.ctx.controller.state
        color = {"running": theme.GREEN, "paused": theme.YELLOW, "stopping": theme.ORANGE}.get(st, theme.GREY)
        label = {"running": "Engine running", "paused": "Engine paused", "stopping": "Stopping…"}.get(st, "Engine idle")
        self.engine.setText(f"<span style='color:{color}; font-size:14pt'>●</span> {label}")
        r = self.ctx.db.one("SELECT MAX(finished_at) t FROM sessions WHERE project_id=?", (self.ctx.project_id,))
        self.sync.setText(f"Last sync: {r['t'] if r and r['t'] else '—'}")
        n = len(self.notifications)
        self.bell.setText(f"🔔{n}" if n else "🔔")

    def _fill_bell(self):
        self.bell_menu.clear()
        items = self.notifications[-15:][::-1]
        alerts = self.ctx.db.q("SELECT * FROM alerts WHERE project_id=? AND is_read=0 ORDER BY id DESC LIMIT 10", (self.ctx.project_id,))
        if not items and not alerts:
            self.bell_menu.addAction("No notifications").setEnabled(False)
        for a in alerts:
            self.bell_menu.addAction(f"⚠ {a['message'][:90]}")
        for t, title, msg in items:
            self.bell_menu.addAction(f"{t}  {title}: {msg[:80]}")
        self.bell_menu.addSeparator()
        clr = self.bell_menu.addAction("Mark all as read")
        clr.triggered.connect(self._clear_notifications)

    def _clear_notifications(self):
        self.notifications.clear()
        self.ctx.db.exec("UPDATE alerts SET is_read=1 WHERE project_id=?", (self.ctx.project_id,))
        self._update_header()

    def notify(self, title: str, message: str, desktop: bool = False):
        self.notifications.append((datetime.now().strftime("%H:%M"), title, message))
        if self.ctx.settings.in_app_notifications:
            self.statusBar().showMessage(f"{title}: {message}", 8000)
        if (desktop or self.isHidden()) and self.ctx.settings.desktop_notifications and QSystemTrayIcon.supportsMessages():
            self.tray.showMessage(title, message, app_icon(), 6000)
        self._update_header()

    # ------------------------------------------------------------ engine & scheduler
    def _engine_event(self, e):
        t = e.get("type")
        if t == "state":
            self._update_header()
        elif t == "alert":
            self.notify("Alert", e["message"], desktop=True)
        elif t == "finished":
            c = e["counts"]
            self.notify("Extraction finished", f"Session #{e['session_id']}: {e['status'].replace('_', ' ')} · "
                        f"{c.get('done', 0)} done, {c.get('failed', 0)} failed, {c.get('pending', 0)} pending", desktop=True)
            self.ctx.bus.data_changed.emit()
            self._update_header()
            self.show_page(self.stack.currentIndex())

    def run_project_job(self, pid: int, trigger: str = "schedule") -> bool:
        if self.ctx.controller.is_running:
            return False
        p = self.ctx.db.project(pid)
        kws, pins = json.loads(p["keywords_json"] or "[]"), json.loads(p["pins_json"] or "[]")
        if not kws or not pins:
            self.notify("Scheduler", f"Project '{p['name']}' has no saved keywords/PIN codes; job skipped.")
            return False
        sid = self.ctx.controller.start(pid, kws, pins, trigger=trigger)
        self.notify("Scheduled extraction started", f"{p['name']} · session #{sid}", desktop=True)
        return True

    def _scheduler_tick(self):
        for job in sch.due_jobs(self.ctx.db):
            if self.ctx.controller.is_running:
                return  # try again on the next tick
            started = self.run_project_job(job["project_id"])
            sch.mark_ran(self.ctx.db, job["id"], self.ctx.controller.session_id if started else None)

    def _startup_checks(self):
        rs = self.ctx.db.resumable_sessions(self.ctx.project_id)
        if rs:
            self.notify("Interrupted session found",
                        f"Session #{rs[0]['id']} has unfinished tasks. Use 'Continue interrupted session' on New Extraction.")
        if sch.due_jobs(self.ctx.db):
            self.notify("Scheduler", "Monitoring jobs were due while the app was closed; running them now.")
            self._scheduler_tick()

    # ------------------------------------------------------------ close / tray
    def _restore_from_tray(self):
        self.showNormal()
        self.activateWindow()

    def closeEvent(self, ev):
        if self._quitting:
            ev.accept()
            return
        schedules = self.ctx.db.one("SELECT COUNT(*) n FROM schedules WHERE enabled=1")["n"]
        if self.ctx.controller.is_running or schedules:
            box = QMessageBox(self)
            box.setWindowTitle(__app_name__)
            what = "An extraction is running." if self.ctx.controller.is_running else f"{schedules} monitoring schedule(s) enabled."
            box.setText(f"{what}\n\nMinimise to the system tray to keep it going, or quit? "
                        "Monitoring does NOT continue after the application quits.")
            tray = box.addButton("Minimise to tray", QMessageBox.AcceptRole)
            quit_ = box.addButton("Quit", QMessageBox.DestructiveRole)
            box.addButton(QMessageBox.Cancel)
            box.exec()
            if box.clickedButton() is tray:
                ev.ignore()
                self.hide()
                self.notify("Still running", "Blinkit Intelligence Pro is running in the system tray.", desktop=True)
                return
            if box.clickedButton() is not quit_:
                ev.ignore()
                return
        self._shutdown()
        ev.accept()
        QApplication.instance().quit()

    def _shutdown(self):
        self._quitting = True
        self.timer.stop()
        if self.ctx.controller.is_running:
            self.statusBar().showMessage("Stopping extraction and saving partial results…")
            QApplication.processEvents()
            self.ctx.controller.stop()
            self.ctx.controller.wait(90)
        self.tray.hide()

    def force_quit(self):
        self._shutdown()
        QApplication.instance().quit()
