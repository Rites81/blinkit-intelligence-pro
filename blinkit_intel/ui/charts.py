"""QtCharts helpers (interactive: hover tooltips, legend toggling, zoom on line charts)."""
from __future__ import annotations

from datetime import datetime

from PySide6.QtCharts import (QBarCategoryAxis, QBarSeries, QBarSet, QChart, QChartView, QDateTimeAxis, QLineSeries,
                              QPieSeries, QScatterSeries, QValueAxis)
from PySide6.QtCore import QDateTime, QMargins, Qt
from PySide6.QtGui import QColor, QCursor, QFont, QPainter
from PySide6.QtWidgets import QToolTip

from . import theme

PALETTE = [theme.GREEN, theme.YELLOW, "#2F80ED", theme.ORANGE, "#9B51E0", theme.RED, "#00A3A3", theme.GREY]


def _chart(title: str = "") -> QChart:
    c = QChart()
    c.setTitle(title)
    f = QFont("Segoe UI", 10)
    f.setBold(True)
    c.setTitleFont(f)
    c.setBackgroundRoundness(12)
    c.setMargins(QMargins(6, 6, 6, 6))
    c.setAnimationOptions(QChart.SeriesAnimations)
    c.legend().setAlignment(Qt.AlignBottom)
    return c


def view(chart: QChart, min_h: int = 240) -> QChartView:
    v = QChartView(chart)
    v.setRenderHint(QPainter.Antialiasing)
    v.setMinimumHeight(min_h)
    return v


def donut(data: dict[str, float], title: str = "", colors: dict[str, str] | None = None) -> QChart:
    c = _chart(title)
    s = QPieSeries()
    s.setHoleSize(0.55)
    total = sum(data.values()) or 1
    for i, (k, v) in enumerate(data.items()):
        if v <= 0:
            continue
        sl = s.append(f"{k} ({int(v)})", v)
        sl.setColor(QColor((colors or {}).get(k, PALETTE[i % len(PALETTE)])))
        sl.hovered.connect(lambda on, sl=sl, v=v: (sl.setExploded(on), on and QToolTip.showText(
            QCursor.pos(), f"{sl.label()}  {v / total:.0%}")))
    c.addSeries(s)
    c.legend().setAlignment(Qt.AlignRight)
    if not s.count():
        c.setTitle(f"{title} — no data yet")
    return c


def bars(categories: list[str], sets: dict[str, list[float]], title: str = "", colors: dict[str, str] | None = None,
         y_title: str = "") -> QChart:
    c = _chart(title)
    series = QBarSeries()
    for i, (name, vals) in enumerate(sets.items()):
        b = QBarSet(name)
        b.append([float(v or 0) for v in vals])
        b.setColor(QColor((colors or {}).get(name, PALETTE[i % len(PALETTE)])))
        b.hovered.connect(lambda on, idx, b=b: on and QToolTip.showText(
            QCursor.pos(),
            f"{b.label()} · {categories[idx] if idx < len(categories) else ''}: {b.at(idx):g}"))
        series.append(b)
    c.addSeries(series)
    ax = QBarCategoryAxis()
    ax.append([x[:18] for x in categories] or [""])
    c.addAxis(ax, Qt.AlignBottom)
    series.attachAxis(ax)
    ay = QValueAxis()
    ay.setLabelFormat("%d")
    ay.setTitleText(y_title)
    mx = max([max(v) for v in sets.values() if v] or [1])
    top = max(1, int(mx * 1.15 + 0.999))
    step = max(1, (top + 4) // 5)
    top = step * ((top + step - 1) // step)
    ay.setRange(0, top)
    ay.setTickCount(top // step + 1)  # integer ticks only
    c.addAxis(ay, Qt.AlignLeft)
    series.attachAxis(ay)
    return c


def price_lines(series_data: dict[str, list[tuple[str, float]]], title: str = "Price history") -> QChart:
    c = _chart(title)
    ax = QDateTimeAxis()
    ax.setFormat("dd MMM HH:mm")
    ax.setTickCount(6)
    ay = QValueAxis()
    ay.setLabelFormat("₹%.0f")
    c.addAxis(ax, Qt.AlignBottom)
    c.addAxis(ay, Qt.AlignLeft)
    lo, hi, t0, t1 = None, None, None, None
    for i, (name, pts) in enumerate(series_data.items()):
        ls, sc = QLineSeries(), QScatterSeries()
        ls.setName(name)
        sc.setMarkerSize(8)
        col = QColor(PALETTE[i % len(PALETTE)])
        ls.setColor(col)
        sc.setColor(col)
        for ts, val in pts:
            if val is None:
                continue
            ms = QDateTime.fromString(ts, "yyyy-MM-dd HH:mm:ss").toMSecsSinceEpoch()
            ls.append(ms, val)
            sc.append(ms, val)
            lo = val if lo is None else min(lo, val)
            hi = val if hi is None else max(hi, val)
            t0 = ms if t0 is None else min(t0, ms)
            t1 = ms if t1 is None else max(t1, ms)
        sc.hovered.connect(lambda p, on, name=name: on and QToolTip.showText(
            QCursor.pos(),
            f"{name}\n{QDateTime.fromMSecsSinceEpoch(int(p.x())).toString('dd MMM yyyy HH:mm')}\n₹{p.y():,.2f}"))
        for s in (ls, sc):
            c.addSeries(s)
            s.attachAxis(ax)
            s.attachAxis(ay)
        c.legend().markers(sc)[0].setVisible(False)
    if lo is not None:
        pad = max(1.0, (hi - lo) * 0.15)
        ay.setRange(max(0, lo - pad), hi + pad)
        if t0 == t1:
            t0 -= 3600_000
            t1 += 3600_000
        ax.setRange(QDateTime.fromMSecsSinceEpoch(t0), QDateTime.fromMSecsSinceEpoch(t1))
    else:
        c.setTitle(f"{title} — select a product with history")
    return c
