import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from PySide6.QtWidgets import QApplication
from blinkit_app.gui import app_icon
app = QApplication([])
out = Path(sys.argv[1]); out.parent.mkdir(parents=True, exist_ok=True)
assert app_icon().pixmap(256, 256).save(str(out), "ICO")
