"""Application entry point."""
from __future__ import annotations

import logging
import re
import sys
from logging.handlers import RotatingFileHandler


class _RedactSecrets(logging.Filter):
    """Never let session tokens/cookies reach the log file."""
    PAT = re.compile(r"(session_token|auth_key|access_token|cookie|authorization|gr_1_[a-z]+)=([^&\s;]+)", re.I)

    def filter(self, record):
        record.msg = self.PAT.sub(r"\1=REDACTED", str(record.msg))
        return True


def setup_logging(debug: bool):
    from .config import app_data_dir
    h = RotatingFileHandler(app_data_dir() / "app.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    h.addFilter(_RedactSecrets())
    root = logging.getLogger()
    root.addHandler(h)
    root.setLevel(logging.DEBUG if debug else logging.INFO)


def selftest() -> int:
    """`Blinkit Intelligence Pro.exe --selftest`: verifies the packaged app offline (no Blinkit traffic).
    Writes the result to %LOCALAPPDATA%\\BlinkitIntelligencePro\\selftest.txt."""
    import asyncio
    import tempfile
    import traceback
    from pathlib import Path

    from .config import app_data_dir
    lines = []
    ok = True
    try:
        from .db.database import Database
        from .reporting.excel import generate_report
        import blinkit_intel.ui.main_window  # noqa: F401  (Qt + all pages import)
        d = Path(tempfile.mkdtemp())
        db = Database(d / "t.db")
        pid = db.ensure_default_project()
        generate_report(db, pid, d / "r.xlsx")
        db.close()
        lines.append("imports, database, excel: OK")

        async def browser():
            from .integration.blinkit import ensure_browser_path
            ensure_browser_path()
            from playwright.async_api import async_playwright
            async with async_playwright() as p:
                b = await p.chromium.launch(headless=True)
                pg = await b.new_page()
                await pg.goto("about:blank")
                v = b.version
                await b.close()
                return v
        lines.append(f"bundled Chromium: OK (version {asyncio.run(browser())})")
    except Exception:
        ok = False
        lines.append("FAILED:\n" + traceback.format_exc())
    (app_data_dir() / "selftest.txt").write_text("\n".join(lines), encoding="utf-8")
    return 0 if ok else 1


def main() -> int:
    if "--selftest" in sys.argv:
        return selftest()
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QMessageBox

    from . import __app_name__
    from .config import load_settings
    from .db.database import Database

    settings = load_settings()
    setup_logging(settings.debug_mode)
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv)
    app.setApplicationName(__app_name__)
    app.setOrganizationName("BlinkitIntelligencePro")
    app.setQuitOnLastWindowClosed(False)

    def excepthook(t, v, tb):
        logging.getLogger("bip").error("Unhandled error", exc_info=(t, v, tb))
        QMessageBox.critical(None, __app_name__, f"Unexpected error: {v}\n\nDetails were written to the log file.")
    sys.excepthook = excepthook

    try:
        db = Database(settings.db_path())
    except Exception as e:
        QMessageBox.critical(None, __app_name__, f"Cannot open the database at {settings.db_path()}:\n{e}")
        return 1
    db.mark_interrupted()  # crash recovery: unfinished sessions become resumable checkpoints

    from .ui.context import AppContext
    from .ui.main_window import MainWindow
    ctx = AppContext(db, settings)
    win = MainWindow(ctx)
    win.show()
    app.lastWindowClosed.connect(lambda: None)
    code = app.exec()
    db.close()
    return code


if __name__ == "__main__":
    sys.exit(main())
