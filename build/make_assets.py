"""Build helper: writes assets/icon.ico, sample input files and the clearly-labelled SAMPLE report.

The sample report is generated from SYNTHETIC test data through the real pipeline (controller,
matcher, classifier, report engine) so it shows the exact output format. Every product name starts
with "SAMPLE" and the summary sheet states that the values are not real Blinkit prices.
"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["BIP_DATA_DIR"] = tempfile.mkdtemp(prefix="bip_build_")


def icon():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from blinkit_intel.ui.main_window import app_icon
    (ROOT / "assets").mkdir(exist_ok=True)
    app_icon().pixmap(256, 256).save(str(ROOT / "assets" / "icon.ico"))
    app_icon().pixmap(256, 256).save(str(ROOT / "assets" / "icon.png"))


def samples():
    from openpyxl import Workbook
    d = ROOT / "samples"
    d.mkdir(exist_ok=True)
    (d / "sample_keywords.csv").write_text("Keyword,Group\nDigital BP Machine,Healthcare\nCervical Collar,Healthcare\n"
                                           "Amul Butter,Grocery\nToned Milk,Grocery\n", encoding="utf-8")
    (d / "sample_pincodes.csv").write_text("PIN Code,City\n110001,New Delhi\n400001,Mumbai\n560034,Bengaluru\n"
                                           "122002,Gurugram\n744101,Sri Vijaya Puram\n", encoding="utf-8")
    wb = Workbook()
    ws = wb.active
    ws.append(["Keyword"])
    for k in ["Digital BP Machine", "Cervical Collar", "Knee Support", "Digital Thermometer"]:
        ws.append([k])
    wb.save(d / "sample_keywords.xlsx")


def sample_report():
    from openpyxl import load_workbook
    from openpyxl.styles import Font, PatternFill

    from blinkit_intel.config import Settings
    from blinkit_intel.core.models import Serviceability
    from blinkit_intel.db import Database
    from blinkit_intel.engine.controller import ExtractionController
    from blinkit_intel.reporting.excel import generate_report
    from conftest import FakeClient, FakeResolver, bp

    db = Database(Path(os.environ["BIP_DATA_DIR"]) / "sample.db")
    pid = db.create_project("SAMPLE - Healthcare Products")
    s = Settings(request_delay_sec=0, backoff_base_sec=0.01)
    ctl = ExtractionController(db, s, FakeResolver(), client_factory=FakeClient)
    for i, f in enumerate((1.0, 0.9)):
        FakeClient.script_location = {"744101": Serviceability.UNSERVICEABLE}
        FakeClient.script_search = {
            ("110001", "Digital BP Machine"): [bp("SAMPLE Digital Blood Pressure Monitor", round(1699 * f), 2198, pid="s1"),
                                               bp("SAMPLE Automatic BP Monitoring Machine", 1852, 2334, pid="s2", stock=i == 0),
                                               bp("SAMPLE Finger Tip Pulse Oximeter", 1399, 2100, pid="s3")],
            ("400001", "Digital BP Machine"): [bp("SAMPLE Digital Blood Pressure Monitor", 1749, 2198, pid="s1", eta="18 mins")],
            ("110001", "Cervical Collar"): [bp("SAMPLE Soft Cervical Support Collar", 449, 599, pid="s4", eta="10 mins"),
                                            bp("SAMPLE Dog Collar", 199, 299, pid="s5")],
            ("400001", "Cervical Collar"): [],
        }
        sid = ctl.start(pid, ["Digital BP Machine", "Cervical Collar"], ["110001", "400001", "744101"])
        ctl.wait(30)
    out = ROOT / "samples" / "SAMPLE_Blinkit_Intelligence_Report.xlsx"
    generate_report(db, pid, out)
    wb = load_workbook(out)
    ws = wb["Executive Summary"]
    ws.insert_rows(3)
    ws["A3"] = "SAMPLE FORMAT ONLY — generated from synthetic test data. These are NOT real Blinkit prices or availability."
    ws["A3"].font = Font(bold=True, color="9C0006")
    ws["A3"].fill = PatternFill("solid", fgColor="FFF2CC")
    wb.save(out)
    db.close()
    print("sample report:", out)


if __name__ == "__main__":
    icon()
    samples()
    sample_report()
