# One-time setup of the Test Buddy web app. Run from the repository folder:
#   powershell -ExecutionPolicy Bypass -File web\setup.ps1
# Needs Python 3.10+ and Node.js 20+. Installs only into this folder (.venv and web\frontend\node_modules).
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

Write-Host "1/3 Python environment (.venv)..."
if (-not (Test-Path "$root\.venv")) { python -m venv "$root\.venv" }
& "$root\.venv\Scripts\python.exe" -m pip install --quiet --upgrade pip
& "$root\.venv\Scripts\python.exe" -m pip install --quiet -e "$root\engine" -e "$root\web\backend[test]"
if ($LASTEXITCODE -ne 0) { throw "Installing the Python packages failed." }

Write-Host "2/3 Web interface packages..."
Push-Location "$root\web\frontend"
try {
    npm install --no-fund --no-audit
    if ($LASTEXITCODE -ne 0) { throw "npm install failed." }
    Write-Host "3/3 Building the web interface..."
    npm run build
    if ($LASTEXITCODE -ne 0) { throw "Building the web interface failed." }
} finally { Pop-Location }

Write-Host ""
Write-Host "Done. Start Test Buddy with:"
Write-Host "  .venv\Scripts\python -m testbuddy_web"
