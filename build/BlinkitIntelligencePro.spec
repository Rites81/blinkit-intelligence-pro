# PyInstaller spec — one-folder build (fast start, Chromium shipped alongside).
# Build with:  build\build.ps1
import os
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))

a = Analysis(
    [os.path.join(ROOT, "run.py")],
    pathex=[ROOT],
    binaries=[],
    datas=collect_data_files("playwright") + [(os.path.join(ROOT, "assets", "icon.png"), "assets")],
    hiddenimports=collect_submodules("blinkit_intel") + ["PySide6.QtCharts", "PySide6.QtNetwork"],
    excludes=["tkinter", "matplotlib", "pandas", "numpy", "IPython", "pytest", "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets",
              "PySide6.Qt3DCore", "PySide6.QtQuick3D", "PySide6.QtMultimedia"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="Blinkit Intelligence Pro",
    icon=os.path.join(ROOT, "assets", "icon.ico"),
    console=False,
    version=None,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="Blinkit Intelligence Pro")
