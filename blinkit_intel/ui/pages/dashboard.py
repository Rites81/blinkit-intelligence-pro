from __future__ import annotations

from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget

from ...analytics import engine as an
from .. import charts, theme
from ..widgets import Card, DataTable, KpiCard


class DashboardPage(QWidget):
    title = "Dashboard"

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        outer.addWidget(sc)
        body = QWidget()
        body.setObjectName("Content")
        sc.setWidget(body)
        lay = QVBoxLayout(body)
        lay.setContentsMargins(24, 20, 24, 24)
        lay.setSpacing(16)

        self.banner = QLabel()
        self.banner.setObjectName("Banner")
        self.banner.setWordWrap(True)
        lay.addWidget(self.banner)

        grid = QGridLayout()
        grid.setSpacing(12)
        specs = [("pins", "PIN codes monitored", "📍"), ("keywords", "Keywords searched", "🔎"),
                 ("unique_products", "Unique products discovered", "📦"), ("in_stock", "Products in stock", "✅"),
                 ("out_of_stock", "Products out of stock", "⛔"), ("unserviceable_pins", "Unserviceable PIN codes", "🚫"),
                 ("avg_eta", "Average delivery time", "⏱"), ("avg_discount", "Average discount", "🏷"),
                 ("price_changes", "Products with price changes", "📈"), ("tasks_completed", "Extraction tasks completed", "⚙")]
        self.kpi = {}
        for i, (k, label, icon) in enumerate(specs):
            c = KpiCard(label, icon)
            self.kpi[k] = c
            grid.addWidget(c, i // 5, i % 5)
        lay.addLayout(grid)

        row = QHBoxLayout()
        self.status_card = Card("Availability mix (latest per PIN × keyword)")
        self.kw_card = Card("Business status by keyword (latest session)")
        row.addWidget(self.status_card, 1)
        row.addWidget(self.kw_card, 2)
        lay.addLayout(row)
        self.status_view = None
        self.kw_view = None

        row2 = QHBoxLayout()
        sc_card = Card("Recent extraction sessions")
        self.sessions = DataTable([("#", "id", "int"), ("Started", "started_at", "text"), ("Status", "status", "text"),
                                   ("Source", "trigger", "text"), ("Tasks", "tasks", "int"), ("Done", "done", "int"),
                                   ("Failed", "failed", "int")])
        self.sessions.setMinimumHeight(220)
        sc_card.lay.addWidget(self.sessions)
        al_card = Card("Recent alerts")
        self.alerts = DataTable([("Time", "created_at", "text"), ("Alert", "message", "text")])
        al_card.lay.addWidget(self.alerts)
        row2.addWidget(sc_card, 3)
        row2.addWidget(al_card, 2)
        lay.addLayout(row2)
        ctx.bus.data_changed.connect(self.refresh)
        ctx.bus.project_changed.connect(lambda *_: self.refresh())

    def _swap(self, card, attr, chart):
        old = getattr(self, attr)
        if old:
            card.lay.removeWidget(old)
            old.deleteLater()
        v = charts.view(chart, 260)
        card.lay.addWidget(v)
        setattr(self, attr, v)

    def refresh(self):
        db, pid = self.ctx.db, self.ctx.project_id
        k = an.kpis(db, pid)
        for key, card in self.kpi.items():
            v = k.get(key)
            card.set(v, " min" if key == "avg_eta" else "%" if key == "avg_discount" else "")
        if not k["tasks_completed"]:
            self.banner.setText("No extraction data yet for this project. Go to <b>New Extraction</b> to run a live "
                                "extraction, or import a HAR file saved from your own browser. Nothing on this dashboard "
                                "is sample or simulated data: every number comes from stored extraction results.")
            self.banner.show()
        else:
            self.banner.hide()
        self._swap(self.status_card, "status_view", charts.donut(k["status_counts"], "", theme.STATUS_COLORS))
        sid = an.latest_session_id(db, pid)
        ks = an.keyword_summary(db, sid) if sid else []
        cats = [x["keyword"] for x in ks]
        sets = {b: [x[b] for x in ks] for b in an.BUSINESS}
        self._swap(self.kw_card, "kw_view", charts.bars(cats, sets, "", theme.STATUS_COLORS, "PIN codes"))
        rows = []
        for s in db.sessions(pid, 15):
            c = db.task_counts(s["id"])
            rows.append({**dict(s), "trigger": {"manual": "Live", "schedule": "Scheduled", "har_import": "HAR import"}.get(s["trigger"], s["trigger"]),
                         "tasks": sum(c.values()), "done": c.get("done", 0), "failed": c.get("failed", 0)})
        self.sessions.set_rows(rows)
        self.alerts.set_rows([dict(r) for r in db.q("SELECT * FROM alerts WHERE project_id=? ORDER BY id DESC LIMIT 30", (pid,))])
