# One-time setup of the Test Buddy web app. Run from the repository folder:
#   powershell -ExecutionPolicy Bypass -File web\setup.ps1
# Needs Python 3.10+ (use 3.11+: 3.10 is a legacy environment with known vulnerabilities) and Node.js 20+. Installs only into this folder (.venv and web\frontend\node_modules).
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

Write-Host "1/4 Python environment (.venv)..."
if (-not (Test-Path "$root\.venv")) { python -m venv "$root\.venv" }
# Exact, hash-checked versions from the lockfile for this Python (requirements\README.md), pip itself included;
# refuses Python below 3.10.
& "$root\.venv\Scripts\python.exe" "$root\requirements\install.py" web --quiet
if ($LASTEXITCODE -ne 0) { throw "Installing the Python packages failed." }

Write-Host "2/4 Test browser for website testing (Chromium from Playwright, about 150 MB, once)..."
& "$root\.venv\Scripts\python.exe" -m playwright install chromium
if ($LASTEXITCODE -ne 0) {
    Write-Warning ("The Playwright browser could not be downloaded (blocked network?). Website tests can still run " +
                   "with Selenium and the Chrome or Edge on this computer: Devices & settings > Website tests run with > Selenium.")
}

Write-Host "3/4 Web interface packages..."
Push-Location "$root\web\frontend"
try {
    npm install --no-fund --no-audit
    if ($LASTEXITCODE -ne 0) { throw "npm install failed." }
    Write-Host "4/4 Building the web interface..."
    npm run build
    if ($LASTEXITCODE -ne 0) { throw "Building the web interface failed." }
} finally { Pop-Location }

Write-Host ""
Write-Host "Done. Start Test Buddy with:"
Write-Host "  .venv\Scripts\python -m testbuddy_web"
