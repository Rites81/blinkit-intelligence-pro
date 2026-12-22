"""Offscreen UI smoke test: every page builds and refreshes with data present (synthetic test data)."""
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")


def test_all_pages_render(tmp_path, monkeypatch, fast_settings, fake_client):
    monkeypatch.setenv("BIP_DATA_DIR", str(tmp_path))
    from PySide6.QtWidgets import QApplication

    from blinkit_intel.alerts.engine import add_rule
    from blinkit_intel.db import Database
    from blinkit_intel.engine.controller import ExtractionController
    from blinkit_intel.ui.context import AppContext
    from blinkit_intel.ui.main_window import MainWindow
    from conftest import FakeResolver, bp

    app = QApplication.instance() or QApplication([])
    db = Database(tmp_path / "ui.db")
    fast_settings.output_dir = str(tmp_path / "out")
    ctx = AppContext(db, fast_settings)
    ctx.resolver = FakeResolver()
    ctx.controller = ExtractionController(db, fast_settings, ctx.resolver, on_event=ctx.bus.engine_event.emit,
                                          client_factory=fake_client)
    add_rule(db, ctx.project_id, "price_drop_pct", 5)
    for price in (2000, 1700):
        fake_client.script_search = {("110001", "digital bp machine"): [bp(price=price), bp("Dog Collar", 50, 60, pid="9")],
                                     ("560001", "digital bp machine"): [bp(price=price + 100, stock=False)]}
        ctx.controller.start(ctx.project_id, ["digital bp machine"], ["110001", "560001"])
        ctx.controller.wait(20)
    win = MainWindow(ctx)
    for i in range(len(win.pages)):
        win.show_page(i)
        app.processEvents()
    # product page shows matched rows, comparison flags, history finds the change
    assert win.pages[2].table.model_.rowCount() == 2
    assert win.pages[6].table.model_.rowCount() >= 1
    assert win.pages[5].grid.rowCount() == 2
    assert db.one("SELECT COUNT(*) n FROM alerts")["n"] >= 1
    grab = win.grab()
    grab.save(str(tmp_path / "shot.png"))
    win._quitting = True
    win.tray.hide()
    win.close()
    db.close()
