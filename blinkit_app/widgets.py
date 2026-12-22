"""Theme, small helpers and hand-drawn charts."""
from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QPointF, QRectF, Qt, QThread, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QBoxLayout, QFrame, QHBoxLayout, QLabel, QLayout, QPushButton, QTableWidget, QTableWidgetItem,
                               QToolTip, QVBoxLayout, QWidget)

from .export import STATUS_STYLE
from .models import IN_STOCK, OUT_OF_STOCK, STATUSES, UNAVAILABLE, UNSERVICEABLE

GREEN, INK, MUTED, GRID = "#0c831f", "#1f2937", "#6b7280", "#e5e9ef"
STATUS_COLOR = {IN_STOCK: "#008a17", OUT_OF_STOCK: "#d03b3b", UNAVAILABLE: "#f2a600", UNSERVICEABLE: "#8a8f98"}
SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
QSS = """
* { font-family: 'Segoe UI'; font-size: 13px; color: #1f2937; }
QMainWindow, QDialog, QScrollArea, #page { background: #f3f5f8; }
QFrame#card { background: white; border: 1px solid #e1e6ed; border-radius: 10px; }
QLabel { background: transparent; }
QFrame#nav { background: #12251a; }
QFrame#nav QLabel { color: #9db3a4; }
QFrame#nav QLabel#brand { color: white; font-size: 17px; font-weight: 700; }
QFrame#nav QPushButton { background: transparent; border: none; border-radius: 6px; color: #d5e2d9; text-align: left; padding: 9px 12px; }
QFrame#nav QPushButton:hover { background: #1d3a29; }
QFrame#nav QPushButton:checked { background: #0c831f; color: white; font-weight: 600; }
QFrame#top { background: white; border-bottom: 1px solid #e1e6ed; }
QLabel#title { font-size: 20px; font-weight: 700; }
QLabel#h { font-weight: 600; font-size: 14px; }
QLabel#muted { color: #6b7280; font-size: 12px; }
QLabel#metric { font-size: 20px; font-weight: 700; }
QSpinBox, QDoubleSpinBox, QComboBox, QDateEdit { min-height: 28px; }
QPlainTextEdit, QTextEdit, QLineEdit, QListWidget, QTableWidget { background: white;
  border: 1px solid #cfd6e0; border-radius: 6px; padding: 4px; selection-background-color: #0c831f; selection-color: white; }
QTableWidget { padding: 0; gridline-color: #eef1f5; }
QTableWidget::item:selected { background: #dff0e2; color: #1f2937; }
QAbstractSpinBox QLineEdit { border: none; padding: 0; background: transparent; }
QScrollBar:vertical { background: transparent; width: 11px; margin: 1px; }
QScrollBar:horizontal { background: transparent; height: 11px; margin: 1px; }
QScrollBar::handle { background: #c5cdd8; border-radius: 4px; min-height: 28px; min-width: 28px; }
QScrollBar::handle:hover { background: #9aa5b4; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page, QTableCornerButton::section, QAbstractScrollArea::corner { background: transparent; border: none; }
QHeaderView { background: #eaf3ec; border: none; }
QPlainTextEdit:focus, QLineEdit:focus { border: 1px solid #0c831f; }
QPushButton { background: white; border: 1px solid #cfd6e0; border-radius: 6px; padding: 7px 12px; }
QPushButton:hover { background: #eef2f6; }
QPushButton:disabled { color: #a3abb8; background: #f3f5f8; }
QPushButton#primary { background: #0c831f; color: white; border: none; font-weight: 600; padding: 8px 14px; }
QPushButton#primary:hover { background: #0a6e1a; }
QPushButton#primary:disabled { background: #a9ceb0; }
QPushButton#danger { background: #c62828; color: white; border: none; font-weight: 600; padding: 8px 14px; }
QPushButton#danger:hover { background: #a61f1f; }
QPushButton#danger:disabled { background: #e6b9b9; }
QProgressBar { border: none; border-radius: 6px; background: #e1e6ed; height: 18px; text-align: center; font-weight: 600; }
QProgressBar::chunk { background: #f8cb46; border-radius: 6px; }
QHeaderView::section { background: #eaf3ec; color: #1f2937; padding: 7px 6px; border: none; border-bottom: 1px solid #cfe3d3; font-weight: 600; }
QTabWidget::pane { border: none; }
QTabBar::tab { padding: 8px 16px; background: transparent; color: #6b7280; }
QTabBar::tab:selected { color: #0c831f; border-bottom: 2px solid #0c831f; font-weight: 600; }
QToolTip { background: #1f2937; color: white; border: none; padding: 5px; }
"""


def app_icon() -> QIcon:
    pm = QPixmap(256, 256)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#1f3864"))
    p.drawRoundedRect(8, 8, 240, 240, 48, 48)
    for i, (h, c) in enumerate(((70, "#ffffff"), (110, "#f8cb46"), (150, "#35b04b"))):
        p.setBrush(QColor(c))
        p.drawRoundedRect(56 + i * 52, 204 - h, 38, h, 8, 8)
    p.end()
    return QIcon(pm)


class Job(QThread):
    """Run a function off the UI thread; `done` carries (result, error)."""
    done = Signal(object, object)
    _alive: set = set()

    def __init__(self, fn, on_done):
        super().__init__()
        self.fn = fn
        self.done.connect(on_done)
        self.finished.connect(lambda: Job._alive.discard(self))
        Job._alive.add(self)
        self.start()

    def run(self):
        try:
            self.done.emit(self.fn(), None)
        except Exception as e:  # noqa: BLE001 - shown to the user by on_done
            self.done.emit(None, e)


def label(text="", name="muted", wrap=False) -> QLabel:
    w = QLabel(text, objectName=name)
    w.setWordWrap(wrap)
    return w


def button(text, slot, name="", tip="") -> QPushButton:
    b = QPushButton(text, objectName=name)
    b.clicked.connect(lambda *_: slot())
    b.setToolTip(tip)
    return b


def fill(lay: QBoxLayout, *items):
    for w in items:
        if w is None:
            lay.addStretch(1)
        elif isinstance(w, tuple):
            (lay.addLayout if isinstance(w[0], QLayout) else lay.addWidget)(w[0], w[1])
        elif isinstance(w, QLayout):
            lay.addLayout(w)
        else:
            lay.addWidget(w)
    return lay


def row(*items) -> QHBoxLayout:
    lay = QHBoxLayout()
    lay.setSpacing(8)
    return fill(lay, *items)


def card(*items, title="") -> QFrame:
    f = QFrame(objectName="card")
    lay = QVBoxLayout(f)
    lay.setContentsMargins(14, 12, 14, 12)
    lay.setSpacing(8)
    return fill(lay, *([label(title, "h")] if title else []), *items) and f


class Metric(QFrame):
    def __init__(self, title):
        super().__init__(objectName="card")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(2)
        self.value = label("–", "metric")
        fill(lay, label(title), self.value)

    def set(self, v):
        self.value.setText("–" if v is None else f"{v:,}" if isinstance(v, int) else str(v))


class Cell(QTableWidgetItem):
    """Shows text but sorts by the underlying value."""

    def __init__(self, text, key=None):
        super().__init__(text)
        self.key = text.casefold() if key is None else key

    def __lt__(self, other):
        try:
            return self.key < other.key
        except TypeError:
            return str(self.key) < str(other.key)


def rupee(v) -> Cell:
    return Cell("" if v is None else f"₹{v:,.2f}".replace(".00", ""), -1 if v is None else v)


def percent(v, signed=False) -> Cell:
    return Cell("" if v is None else f"{v:+.1%}" if signed else f"{v:.1%}", -9 if v is None else v)


def number(v) -> Cell:
    return Cell("" if v is None else f"{v:,}", -1 if v is None else v)


def when(ts) -> Cell:
    try:
        return Cell(datetime.fromisoformat(ts).strftime("%d %b %Y, %H:%M"), ts)
    except (TypeError, ValueError):
        return Cell("")


def status(s) -> Cell:
    c = Cell(s or "")
    if s in STATUS_STYLE:
        bg, fg = STATUS_STYLE[s]
        c.setBackground(QBrush(QColor("#" + bg)))
        c.setForeground(QBrush(QColor("#" + fg)))
        c.setTextAlignment(Qt.AlignCenter)
    return c


class Table(QTableWidget):
    LIMIT = 3000

    def __init__(self, heads, widths, sort=True):
        super().__init__(0, len(heads))
        self.setHorizontalHeaderLabels(heads)
        for i, w in enumerate(widths):
            self.setColumnWidth(i, w)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(32)
        self.horizontalHeader().setHighlightSections(False)
        self.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.setShowGrid(True)
        self.horizontalHeader().setSortIndicator(-1, Qt.AscendingOrder)  # keep the given order until a heading is clicked
        self.sort = sort
        self.setSortingEnabled(sort)

    def load(self, rows, build):
        """`build(item)` returns the cells of one row; the item itself is kept for data()."""
        self.setUpdatesEnabled(False)
        self.setSortingEnabled(False)
        rows = rows[:self.LIMIT]
        self.setRowCount(len(rows))
        for n, r in enumerate(rows):
            self._put(n, r, build(r))
        self.setSortingEnabled(self.sort)
        self.setUpdatesEnabled(True)

    def add(self, item, cells):
        if self.rowCount() < self.LIMIT:
            n = self.rowCount()
            self.insertRow(n)
            self._put(n, item, cells)

    def _put(self, n, r, cells):
        for i, c in enumerate(cells):
            c = c if isinstance(c, QTableWidgetItem) else Cell("" if c is None else str(c))
            if not c.toolTip():
                c.setToolTip(c.text())
            if not i:
                c.setData(Qt.UserRole, r)
            self.setItem(n, i, c)

    def current(self):
        it = self.item(self.currentRow(), 0) if self.currentRow() >= 0 else None
        return it.data(Qt.UserRole) if it else None

    def chosen(self) -> list:
        return [self.item(i.row(), 0).data(Qt.UserRole) for i in self.selectionModel().selectedRows()]


class Chart(QWidget):
    """Base: hover targets are (rect, text) pairs collected while painting."""

    def __init__(self, height=230):
        super().__init__()
        self.setMinimumHeight(height)
        self.setMouseTracking(True)
        self.targets: list[tuple[QRectF, str]] = []
        self.data = None

    def show_data(self, data):
        self.data = data
        self.update()

    def mouseMoveEvent(self, e):
        hit = next((t for r, t in self.targets if r.contains(e.position())), "")
        QToolTip.showText(e.globalPosition().toPoint(), hit, self) if hit else QToolTip.hideText()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        self.targets = []
        if not self.data:
            p.setPen(QColor(MUTED))
            p.drawText(self.rect(), Qt.AlignCenter, self.empty)
        else:
            self.draw(p, self.width(), self.height())
        p.end()

    empty = "No data yet. Run an extraction to fill this chart."

    @staticmethod
    def text(p, rect, flags, s, color=INK, size=9, bold=False):
        f = QFont("Segoe UI", size)
        f.setBold(bold)
        p.setFont(f)
        p.setPen(QColor(color))
        p.drawText(rect, flags, p.fontMetrics().elidedText(s, Qt.ElideRight, int(rect.width())))


class Donut(Chart):
    """data: {status: count}"""

    def draw(self, p, w, h):
        total = sum(self.data.values())
        if not total:
            return self.text(p, QRectF(0, 0, w, h), Qt.AlignCenter, self.empty, MUTED)
        size = min(h - 16, w * .5)
        box = QRectF(10, (h - size) / 2, size, size)
        thick = size * .17
        ring = box.adjusted(thick / 2, thick / 2, -thick / 2, -thick / 2)
        start = 90.0
        shown = [(s, self.data.get(s, 0)) for s in STATUSES]
        gap = 2.2 if sum(n > 0 for _, n in shown) > 1 else 0
        for s, n in shown:
            if n:
                span = 360 * n / total
                p.setPen(QPen(QColor(STATUS_COLOR[s]), thick, Qt.SolidLine, Qt.FlatCap))
                p.drawArc(ring, int((start - gap / 2) * 16), int(-max(span - gap, .6) * 16))
                start -= span
        self.text(p, box.adjusted(0, -8, 0, -8), Qt.AlignCenter, f"{total:,}", INK, 18, True)
        self.text(p, box.adjusted(0, 30, 0, 30), Qt.AlignCenter, "checks", MUTED)
        x, y = box.right() + 22, h / 2 - 52
        for s, n in shown:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(STATUS_COLOR[s]))
            p.drawRoundedRect(QRectF(x, y + 6, 11, 11), 3, 3)
            r = QRectF(x + 18, y, w - x - 20, 24)
            self.text(p, r, Qt.AlignVCenter, f"{s}   {n:,}  ({n / total:.0%})")
            self.targets.append((QRectF(x, y, w - x, 24), f"{s}: {n:,} of {total:,} checks"))
            y += 27


class StackedBars(Chart):
    """data: [(keyword, {status: count})]"""

    def draw(self, p, w, h):
        rows = self.data[:7]
        lx = 0.0
        for s in STATUSES:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(STATUS_COLOR[s]))
            p.drawRoundedRect(QRectF(lx, 6, 10, 10), 3, 3)
            self.text(p, QRectF(lx + 15, 0, 130, 22), Qt.AlignVCenter, s, MUTED)
            lx += p.fontMetrics().horizontalAdvance(s) + 34
        left = min(150, w * .3)
        step = min(34, (h - 34) / len(rows))
        top = max(sum(c.values()) for _, c in rows) or 1
        for i, (kw, c) in enumerate(rows):
            y = 32 + i * step
            self.text(p, QRectF(0, y, left - 10, step), Qt.AlignVCenter | Qt.AlignRight, kw)
            x, full = left, w - left - 36
            for s in STATUSES:
                n = c.get(s, 0)
                if not n:
                    continue
                bw = full * n / top
                r = QRectF(x, y + step / 2 - 8, max(bw - 2, 1), 16)
                path = QPainterPath()
                path.addRoundedRect(r, 3, 3)
                p.fillPath(path, QColor(STATUS_COLOR[s]))
                self.targets.append((r.adjusted(0, -6, 2, 6), f"{kw}\n{s}: {n} PIN code(s)"))
                x += bw
            self.text(p, QRectF(x + 5, y, 34, step), Qt.AlignVCenter, str(sum(c.values())), MUTED)


class LineChart(Chart):
    """data: {pin: [(timestamp, price)]}, at most eight lines. A null price breaks the line."""
    empty = "Select a product below to see its price history."

    def draw(self, p, w, h):
        lines = list(self.data.items())[:len(SERIES)]
        pts = [(datetime.fromisoformat(t).timestamp(), v) for _, l in lines for t, v in l if v is not None]
        if not pts:
            return self.text(p, QRectF(0, 0, w, h), Qt.AlignCenter, "No prices recorded for this product.", MUTED)
        x0, x1 = min(t for t, _ in pts), max(t for t, _ in pts)
        lo, hi = min(v for _, v in pts), max(v for _, v in pts)
        pad = (hi - lo) * .15 or max(hi * .05, 1)
        lo, hi = max(0, lo - pad), hi + pad
        box = QRectF(62, 28, w - 86, h - 58)

        def at(t, v):
            fx = .5 if x1 == x0 else (t - x0) / (x1 - x0)
            return QPointF(box.left() + fx * box.width(), box.bottom() - (v - lo) / (hi - lo) * box.height())
        for i in range(5):
            v = lo + (hi - lo) * i / 4
            y = at(x0, v).y()
            p.setPen(QPen(QColor(GRID), 1))
            p.drawLine(QPointF(box.left(), y), QPointF(box.right(), y))
            self.text(p, QRectF(0, y - 10, 54, 20), Qt.AlignRight | Qt.AlignVCenter, f"₹{v:,.0f}" if hi - lo >= 8 else f"₹{v:,.1f}", MUTED, 8)
        fmt = "%d %b %H:%M" if x1 - x0 < 5 * 86400 else "%d %b"
        for t, a, dx in ((x0, Qt.AlignLeft, 0), (x1, Qt.AlignRight, -120)) if x1 > x0 else ((x0, Qt.AlignHCenter, -60),):
            self.text(p, QRectF(at(t, lo).x() + dx, box.bottom() + 6, 120, 18), a, datetime.fromtimestamp(t).strftime(fmt), MUTED, 8)
        lx = box.left()
        for i, (pin, l) in enumerate(lines):
            color = QColor(SERIES[i])
            p.setPen(Qt.NoPen)
            p.setBrush(color)
            p.drawRoundedRect(QRectF(lx, 7, 10, 10), 3, 3)
            self.text(p, QRectF(lx + 15, 0, 260, 24), Qt.AlignVCenter, pin)
            lx += p.fontMetrics().horizontalAdvance(pin) + 32
            prev = None
            for t, v in l:
                if v is None:
                    prev = None
                    continue
                q = at(datetime.fromisoformat(t).timestamp(), v)
                if prev:
                    p.setPen(QPen(color, 2))
                    p.drawLine(prev, q)
                prev = q
            for t, v in l:
                if v is not None:
                    q = at(datetime.fromisoformat(t).timestamp(), v)
                    p.setPen(QPen(QColor("white"), 2))
                    p.setBrush(color)
                    p.drawEllipse(q, 5, 5)
                    self.targets.append((QRectF(q.x() - 11, q.y() - 11, 22, 22),
                                         f"{pin}: ₹{v:,.2f}\n{datetime.fromisoformat(t):%d %b %Y, %H:%M}"))
