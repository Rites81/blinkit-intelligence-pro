"""Reusable UI building blocks."""
from __future__ import annotations

from typing import Any, Callable, Optional, Sequence

from PySide6.QtCore import (QAbstractTableModel, QEasingCurve, QModelIndex, QPropertyAnimation, QSortFilterProxyModel,
                            Qt, QUrl)
from PySide6.QtGui import QBrush, QColor, QDesktopServices, QFont
from PySide6.QtWidgets import (QFrame, QGraphicsOpacityEffect, QHBoxLayout, QHeaderView, QLabel, QSizePolicy,
                               QTableView, QVBoxLayout, QWidget)

from . import theme


class Card(QFrame):
    def __init__(self, title: str = "", parent=None):
        super().__init__(parent)
        self.setObjectName("Card")
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(16, 14, 16, 14)
        self.lay.setSpacing(8)
        if title:
            t = QLabel(title)
            t.setObjectName("SectionTitle")
            self.lay.addWidget(t)


class KpiCard(QFrame):
    def __init__(self, label: str, icon: str = "", parent=None):
        super().__init__(parent)
        self.setObjectName("Card")
        self.setMinimumHeight(92)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        top = QHBoxLayout()
        self.label = QLabel(label)
        self.label.setObjectName("KpiLabel")
        self.label.setWordWrap(True)
        top.addWidget(self.label, 1)
        if icon:
            ic = QLabel(icon)
            ic.setStyleSheet(f"font-size:16pt; color:{theme.YELLOW};")
            top.addWidget(ic)
        lay.addLayout(top)
        self.value = QLabel("—")
        self.value.setObjectName("KpiValue")
        lay.addWidget(self.value)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set(self, v: Any, suffix: str = ""):
        self.value.setText("—" if v is None else f"{v:,}{suffix}" if isinstance(v, int) else f"{v}{suffix}")


def pill(text: str, color: str) -> QLabel:
    l = QLabel(text)
    l.setObjectName("Pill")
    l.setStyleSheet(f"background:{color};")
    return l


def fade_in(w: QWidget, ms: int = 220):
    eff = QGraphicsOpacityEffect(w)
    w.setGraphicsEffect(eff)
    a = QPropertyAnimation(eff, b"opacity", w)
    a.setDuration(ms)
    a.setStartValue(0.0)
    a.setEndValue(1.0)
    a.setEasingCurve(QEasingCurve.OutCubic)
    a.finished.connect(lambda: w.setGraphicsEffect(None))
    a.start()
    w._fade = a


class DictTableModel(QAbstractTableModel):
    """Table model over a list of dicts. columns: [(header, key, kind)] kind in text|inr|pct|int|status|bool|float."""

    def __init__(self, columns: Sequence[tuple], rows: list[dict] | None = None, parent=None):
        super().__init__(parent)
        self.columns = list(columns)
        self.rows = rows or []
        self.row_colors: Callable[[dict], Optional[str]] | None = None

    def set_rows(self, rows: list[dict]):
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return len(self.columns)

    def headerData(self, s, o, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and o == Qt.Horizontal:
            return self.columns[s][0]
        return None

    def raw(self, row: int, col: int):
        return self.rows[row].get(self.columns[col][1])

    def data(self, idx, role=Qt.DisplayRole):
        if not idx.isValid():
            return None
        r = self.rows[idx.row()]
        _, key, kind = self.columns[idx.column()]
        v = r.get(key)
        if role == Qt.DisplayRole:
            if v is None or v == "":
                return "—" if kind in ("inr", "pct", "float") else ""
            if kind == "inr":
                return f"₹{v:,.2f}"
            if kind == "pct":
                return f"{v:.1f}%"
            if kind == "bool":
                return "Yes" if v else "No"
            if kind == "stock":
                return "In Stock" if v else "Out of Stock"
            if kind == "float":
                return f"{v:.1f}"
            return str(v)
        if role == Qt.UserRole:  # sort key
            return v if v is not None else (-1e18 if kind in ("inr", "pct", "int", "float") else "")
        if role == Qt.ForegroundRole:
            label = ("In Stock" if v else "Out of Stock") if kind == "stock" else v
            if kind in ("status", "stock") and label in theme.STATUS_COLORS:
                return QBrush(QColor(theme.STATUS_COLORS[label]))
            if kind == "link" and v:
                return QBrush(QColor(theme.GREEN))
        if role == Qt.FontRole and kind in ("status", "stock"):
            f = QFont()
            f.setBold(True)
            return f
        if role == Qt.BackgroundRole and self.row_colors:
            c = self.row_colors(r)
            if c:
                return QBrush(QColor(c))
        if role == Qt.TextAlignmentRole and kind in ("inr", "pct", "int", "float"):
            return int(Qt.AlignRight | Qt.AlignVCenter)
        if role == Qt.ToolTipRole and kind in ("text", "link") and v:
            return str(v)
        return None


class DataTable(QTableView):
    def __init__(self, columns: Sequence[tuple], parent=None):
        super().__init__(parent)
        self.model_ = DictTableModel(columns, parent=self)
        self.proxy = QSortFilterProxyModel(self)
        self.proxy.setSourceModel(self.model_)
        self.proxy.setSortRole(Qt.UserRole)
        self.proxy.setFilterCaseSensitivity(Qt.CaseInsensitive)
        self.proxy.setFilterKeyColumn(-1)
        self.setModel(self.proxy)
        self.setSortingEnabled(True)
        self.setAlternatingRowColors(True)
        self.setSelectionBehavior(QTableView.SelectRows)
        self.verticalHeader().setVisible(False)
        self.verticalHeader().setDefaultSectionSize(30)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.horizontalHeader().setStretchLastSection(True)
        self.setWordWrap(False)
        self.doubleClicked.connect(self._open_link)

    def set_rows(self, rows: list[dict]):
        self.model_.set_rows(rows)
        self.resizeColumnsToContents()
        for i in range(self.model_.columnCount()):
            if self.columnWidth(i) > 380:
                self.setColumnWidth(i, 380)

    def selected_rows(self) -> list[dict]:
        idxs = {self.proxy.mapToSource(i).row() for i in self.selectionModel().selectedRows()}
        return [self.model_.rows[i] for i in sorted(idxs)]

    def visible_rows(self) -> list[dict]:
        return [self.model_.rows[self.proxy.mapToSource(self.proxy.index(i, 0)).row()] for i in range(self.proxy.rowCount())]

    def _open_link(self, idx):
        src = self.proxy.mapToSource(idx)
        _, key, kind = self.model_.columns[src.column()]
        if kind == "link":
            v = self.model_.rows[src.row()].get(key)
            if v and str(v).startswith("https://"):
                QDesktopServices.openUrl(QUrl(v))


def empty_state(text: str) -> QLabel:
    l = QLabel(text)
    l.setAlignment(Qt.AlignCenter)
    l.setWordWrap(True)
    l.setObjectName("Muted")
    l.setStyleSheet("padding: 30px; font-size: 11pt;")
    return l
