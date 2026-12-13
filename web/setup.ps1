# One-time setup of the Test Buddy web app. Run from the repository folder:
#   powershell -ExecutionPolicy Bypass -File web\setup.ps1
# Needs Python 3.11 or newer (3.12 recommended) and Node.js 20+. Installs only into this folder (.venv and web\frontend\node_modules).
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

Write-Host "1/4 Python environment (.venv)..."
$isSupported = "import sys; sys.exit(sys.version_info < (3, 11))"
if (Test-Path "$root\.venv") {
    # An existing .venv keeps the Python it was made with, also after a newer Python is installed.
    & "$root\.venv\Scripts\python.exe" -c $isSupported
    if ($LASTEXITCODE -ne 0) {
        throw ("The .venv folder uses a Python older than 3.11, or one that was removed. Install Python 3.12, delete the " +
               "folder $root\.venv and run this setup again. Your data (web\data) is not in that folder.")
    }
} else {
    if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
        throw "Python was not found. Install Python 3.12 (python.org), open a new window and run this setup again."
    }
    python -c $isSupported
    if ($LASTEXITCODE -ne 0) {
        throw ("The 'python' on this computer is older than 3.11. Install Python 3.12 and run this setup again. If 3.12 is " +
               "already installed next to it, run this first: py -3.12 -m venv `"$root\.venv`"")
    }
    python -m venv "$root\.venv"
    if ($LASTEXITCODE -ne 0) { throw "Creating the Python environment (.venv) failed." }
}
# Exact, hash-checked versions from the lockfile (requirements\README.md), pip itself included.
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
