# Builds dist\Blinkit Intelligence Pro\Blinkit Intelligence Pro.exe (portable folder).
# Usage (from the project root):  powershell -ExecutionPolicy Bypass -File build\build.ps1
param([string]$Python = "python")
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

& $Python -m pip install -r requirements.txt
& $Python -m playwright install chromium
& $Python -m pytest -q
if ($LASTEXITCODE -ne 0) { throw "Tests failed - not building." }
& $Python build\make_assets.py
& $Python -m PyInstaller --noconfirm --clean --distpath dist --workpath build\work build\BlinkitIntelligencePro.spec

# Ship the Playwright Chromium next to the exe so users need nothing installed.
$src = Join-Path $env:LOCALAPPDATA "ms-playwright"
$dst = Join-Path $root "dist\Blinkit Intelligence Pro\ms-playwright"
New-Item -ItemType Directory -Force $dst | Out-Null
Get-ChildItem $src -Directory | Where-Object { $_.Name -like "chromium_headless_shell*" } |
    ForEach-Object { Copy-Item $_.FullName (Join-Path $dst $_.Name) -Recurse -Force }
Copy-Item README.md, LICENSE-NOTICE.txt "dist\Blinkit Intelligence Pro\" -ErrorAction SilentlyContinue
Copy-Item samples "dist\Blinkit Intelligence Pro\samples" -Recurse -Force
Write-Host "Built: dist\Blinkit Intelligence Pro\Blinkit Intelligence Pro.exe"
