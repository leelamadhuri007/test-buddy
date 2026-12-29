# One-time setup of the Test Buddy web app. Run from the repository folder:
#   powershell -ExecutionPolicy Bypass -File web\setup.ps1
# Needs Python 3.11 or newer (3.12 recommended) and Node.js 20.19+, 22.12+ or newer. Installs only into this folder
# (.venv and web\frontend\node_modules). Both programs are checked first, before anything is created or downloaded.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$venv = "$root\.venv"
$venvPython = "$venv\Scripts\python.exe"
$frontend = "$root\web\frontend"

# Windows PowerShell starts programs in the wrong folder, or not at all, when the current folder has [ or ] in its name.
# So everything below runs from the Windows folder and uses full paths.
Push-Location -LiteralPath $env:SystemRoot
try {
    # Prints "python" so that a stand-in which is not Python (the Microsoft Store shortcut) cannot pass as an old Python.
    $isSupported = "import sys; print('python'); sys.exit(sys.version_info < (3, 11))"
    # -LiteralPath: without it, [ and ] in a folder name are read as a search pattern and the folder is not found.
    $venvExists = Test-Path -LiteralPath $venv
    if ($venvExists) {
        if (-not (Test-Path -LiteralPath $venvPython)) {
            throw ("The .venv folder is incomplete: it has no Scripts\python.exe (an earlier setup was probably interrupted). " +
                   "Delete the folder $venv and run this setup again. Your data (web\data) is not in that folder.")
        }
        # An existing .venv keeps the Python it was made with, also after a newer Python is installed.
        & $venvPython -c $isSupported | Out-Null
        if ($LASTEXITCODE -ne 0) {
            throw ("The .venv folder uses a Python older than 3.11, or one that was removed. Install Python 3.12, delete the " +
                   "folder $venv and run this setup again. Your data (web\data) is not in that folder.")
        }
        # Can pip install? Changes nothing and needs no network. "pip --version" also answers when pip is half installed.
        & $venvPython -m pip install --dry-run --no-index --disable-pip-version-check pip | Out-Null
        if ($LASTEXITCODE -ne 0) {
            throw ("The .venv folder is incomplete: its pip is missing or does not work (an earlier setup was probably " +
                   "interrupted). Delete the folder $venv and run this setup again. Your data (web\data) is not in that folder.")
        }
    } else {
        $python = Get-Command python -ErrorAction SilentlyContinue
        if (-not $python) {
            throw "Python was not found. Install Python 3.12 (python.org), open a new window and run this setup again."
        }
        $answer = python -c $isSupported
        $code = $LASTEXITCODE
        if ("$answer".Trim() -ne "python") {
            # A Python really installed from the Microsoft Store is in the same folder, but it answers.
            if ($python.Source -like "*\Microsoft\WindowsApps\*") {
                throw ("Python is not installed: the 'python' on this computer is only Windows' shortcut to the Microsoft Store. " +
                       "Install Python 3.12 from python.org (tick 'Add python.exe to PATH'), open a new window and run this " +
                       "setup again. If Python is already installed, turn the shortcut off: Windows Settings > search for " +
                       "'App execution aliases' > python.exe.")
            }
            throw ("The 'python' on this computer ($($python.Source)) does not work. Install Python 3.12 (python.org), open a " +
                   "new window and run this setup again.")
        }
        if ($code -ne 0) {
            throw ("The 'python' on this computer is older than 3.11. Install Python 3.12 and run this setup again. If 3.12 is " +
                   "already installed next to it, run this first: py -3.12 -m venv `"$venv`"")
        }
    }

    # What the web interface's build tool (Vite) supports: ^20.19.0 || >=22.12.0, see web\frontend\package-lock.json.
    $installNode = "Install the LTS version of Node.js (nodejs.org), open a new window and run this setup again."
    if (-not (Get-Command node -ErrorAction SilentlyContinue)) { throw "Node.js was not found. $installNode" }
    $nodeVersion = "$(node --version)".Trim()
    if ($LASTEXITCODE -ne 0 -or $nodeVersion -notmatch '^v(\d+)\.(\d+)\.') {
        throw "The Node.js on this computer does not work ('node --version' gave no version). $installNode"
    }
    $major, $minor = [int]$Matches[1], [int]$Matches[2]
    if (-not (($major -eq 20 -and $minor -ge 19) -or ($major -eq 22 -and $minor -ge 12) -or $major -gt 22)) {
        throw "Node.js $nodeVersion is not supported: Test Buddy needs 20.19 or newer in version 20, or 22.12 or newer. $installNode"
    }
    if (-not (Get-Command npm -ErrorAction SilentlyContinue)) {
        throw "npm was not found, although it comes with Node.js. $installNode"
    }

    Write-Host "1/4 Python environment (.venv)..."
    if (-not $venvExists) {
        python -m venv $venv
        if ($LASTEXITCODE -ne 0) { throw "Creating the Python environment (.venv) failed." }
    }
    Write-Host "    Warning blocks marked !! that say 'Editable installation' are expected in this step and harmless."
    # Exact, hash-checked versions from the lockfile (requirements\README.md), pip itself included.
    & $venvPython "$root\requirements\install.py" web --quiet
    if ($LASTEXITCODE -ne 0) { throw "Installing the Python packages failed." }

    Write-Host "2/4 Test browser for website testing (Chromium from Playwright, about 440 MB, once)..."
    & $venvPython -m playwright install chromium
    $browserMissing = $LASTEXITCODE -ne 0
    if ($browserMissing) {
        Write-Warning ("The Playwright browser could not be downloaded (blocked network?). Website tests can still run " +
                       "with Selenium and the Chrome or Edge on this computer: Devices & settings > Website tests run with > Selenium.")
    }

    Write-Host "3/4 Web interface packages..."
    # ci, not install: exactly the versions in package-lock.json, which it never changes. It replaces node_modules.
    npm ci --prefix $frontend --no-fund --no-audit
    if ($LASTEXITCODE -ne 0) { throw "Installing the web interface packages (npm ci) failed." }
    Write-Host "4/4 Building the web interface..."
    npm run build --prefix $frontend
    if ($LASTEXITCODE -ne 0) { throw "Building the web interface failed." }

    Write-Host ""
    Write-Host "Done. Start Test Buddy with:"
    # The commands of the Quick start in README.md. Only shown: setup sets no variable.
    Write-Host '  $env:TB_WEB_PASSWORD = "buddy123"'
    Write-Host '  $env:TB_PLAN_VARIABLES = "TB_WEB_PASSWORD"'
    Write-Host '  .venv\Scripts\python -m testbuddy_web'
    Write-Host ""
    Write-Host "The two `$env lines are for the website example (a public demo password). If your plans use other variables, set and list those too."
    Write-Host "Next: create your account on the page that opens, then run the website example (README.md, Quick start, steps 5 to 7)."
    if ($browserMissing) {
        Write-Warning ("The test browser was not downloaded (step 2/4). Before you run a website test, run this setup again, or " +
                       "choose Devices & settings > Website tests run with > Selenium.")
    }
} finally { Pop-Location }
