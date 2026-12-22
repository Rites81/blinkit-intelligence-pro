# Builds dist\BlinkitDataExtractor.exe. Needs Python 3.12. Use a short folder path (Windows path limit).
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
if (-not (Test-Path .venv)) { python -m venv .venv }
.\.venv\Scripts\python -m pip install -q -r requirements.txt pyinstaller pytest
.\.venv\Scripts\python -m pytest -q
.\.venv\Scripts\python tools\make_icon.py build\app.ico
.\.venv\Scripts\python -m PyInstaller --noconfirm --clean --onefile --windowed --name BlinkitDataExtractor `
  --icon "$PSScriptRoot\build\app.ico" --add-data "$PSScriptRoot\blinkit_app\data;blinkit_app\data" --collect-all playwright `
  --specpath build main.py
