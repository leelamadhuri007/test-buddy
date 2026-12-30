#!/bin/sh
# One-time setup of the Test Buddy web app on macOS and Linux. Run from the repository folder:
#   sh web/setup.sh
# On Windows, use web\setup.ps1: both do the same, so change them together.
# For macOS 14 or newer and Ubuntu 22.04 or newer. Other Linux systems: best effort. Alpine: not supported.
# Needs Python 3.11 or newer (3.12 recommended) and Node.js 20.19+, 22.12+ or newer. Both are checked first, before
# anything is created or downloaded. The Python environment and the packages go into this folder (.venv and
# web/frontend/node_modules); the test browser goes into your own browser cache: ~/.cache/ms-playwright on Linux,
# ~/Library/Caches/ms-playwright on macOS.
# Plain sh only: macOS has a very old bash, and Ubuntu's sh is not bash.
set -u

stop() {
    printf '\nSetup stopped: %s\n' "$1" >&2
    exit 1
}
warn() {
    printf '\nWARNING: %s\n' "$1" >&2
}
trap 'stop "it was interrupted. Run it again to finish: your data (web/data) was not touched."' HUP INT TERM

case $0 in
    */*) here=${0%/*} ;;
    *) here=. ;;
esac
root=$(CDPATH='' cd "$here/.." && pwd -P) || stop "the folder of this script could not be opened."
cd "$root" || stop "the folder $root could not be opened."
venv=$root/.venv
venv_python=$venv/bin/python
frontend=$root/web/frontend

# ---- checks: nothing is created, changed or downloaded here

system=$(uname -s)
case $system in
    Darwin | Linux) ;;
    *) stop "this script is for macOS and Linux. On Windows, run: powershell -ExecutionPolicy Bypass -File web\\setup.ps1" ;;
esac

if [ "$(id -u)" = 0 ]; then
    stop "do not run it with sudo or as root. The files it makes would belong to the administrator, so you could not \
update or delete them later, and everything it downloads would run with full rights over this computer. It needs no such \
rights: run it as your normal user, without sudo:  sh web/setup.sh"
fi

if [ "$system" = Darwin ]; then
    macos=$(sw_vers -productVersion)
    case ${macos%%.*} in
        '' | *[!0-9]*) ;;
        *) [ "${macos%%.*}" -ge 14 ] || warn "macOS $macos is not supported: Test Buddy is for macOS 14 or newer. Setup \
goes on, but the test browser will probably not work." ;;
    esac
    install_python="Install Python 3.12 from python.org, open a new terminal window and run this setup again."
else
    case $(ldd --version 2>&1) in
        *musl*) stop "this Linux (Alpine, or another one built on musl) is not supported: Playwright, the test browser's \
package, does not exist for it. Use Ubuntu 22.04 or newer, or Docker (docs/docker.md)." ;;
    esac
    install_python="Install Python 3.12, or another version from 3.11 on, with its venv package (Ubuntu 24.04 or newer, \
Debian 12 or newer:  sudo apt install python3 python3-venv) and run this setup again."
fi

# Prints "python" so that a stand-in which is not Python cannot pass as an old Python.
is_supported="import sys; print('python'); sys.exit(sys.version_info < (3, 11))"
if [ -e "$venv" ] || [ -L "$venv" ]; then
    venv_exists=yes
    again="Delete the folder $venv and run this setup again. Your data (web/data) is not in that folder."
    if [ ! -e "$venv_python" ] && [ ! -L "$venv_python" ]; then
        stop "the .venv folder is incomplete: it has no bin/python (an earlier setup was probably interrupted, or the \
folder was copied from Windows). $again"
    fi
    # An existing .venv keeps the Python it was made with, also after a newer Python is installed.
    "$venv_python" -c "$is_supported" >/dev/null 2>&1 ||
        stop "the .venv folder uses a Python older than 3.11, or one that was removed. Install Python 3.12 if you do not \
have it. $again"
    # Can pip install? Changes nothing and needs no network. "pip --version" also answers when pip is half installed.
    "$venv_python" -m pip install --dry-run --no-index --disable-pip-version-check pip >/dev/null ||
        stop "the .venv folder is incomplete: its pip is missing or does not work (an earlier setup was probably \
interrupted). $again"
else
    venv_exists=no
    python='' too_old='' broken='' stand_in=''
    # python3 is often the system's own, older one, with a newer one next to it.
    for name in python3 python3.12 python3.13 python3.14 python3.11; do
        found=$(command -v "$name") || continue
        # Without Apple's command line tools this is only a stand-in, and starting it opens a window that offers them.
        if [ "$system" = Darwin ] && [ "$found" = /usr/bin/python3 ] && ! xcode-select -p >/dev/null 2>&1; then
            stand_in=yes
            continue
        fi
        if answer=$("$found" -c "$is_supported" 2>/dev/null); then code=0; else code=$?; fi
        if [ "$answer" != python ]; then
            broken=$found
        elif [ "$code" -ne 0 ]; then
            too_old=$found
        else
            python=$found
            break
        fi
    done
    if [ -z "$python" ]; then
        [ -z "$too_old" ] || stop "the Python on this computer ($too_old) is older than 3.11. $install_python"
        [ -z "$broken" ] || stop "the Python on this computer ($broken) does not work. $install_python"
        [ -z "$stand_in" ] || stop "Python is not installed: the python3 on this Mac is only Apple's stand-in, which \
offers developer tools with a Python that is too old. $install_python"
        stop "Python was not found. $install_python"
    fi
    # Debian and Ubuntu leave this part of Python out; without it, "python -m venv" stops with a half-made .venv.
    if ! "$python" -c "import ensurepip, venv" >/dev/null 2>&1; then
        package=$("$python" -c "import sys; print('python%d.%d-venv' % sys.version_info[:2])")
        stop "this Python ($python) cannot make a virtual environment: its venv part is missing. On Ubuntu or Debian, \
install it with:  sudo apt install $package  and run this setup again. On another system, look for Python's venv or \
ensurepip package."
    fi
fi

# What the web interface's build tool (Vite) supports: ^20.19.0 || >=22.12.0, see web/frontend/package-lock.json.
install_node="Install the LTS version of Node.js (nodejs.org), open a new terminal window and run this setup again."
command -v node >/dev/null || stop "Node.js was not found. $install_node"
node_broken="the Node.js on this computer does not work ('node --version' gave no version). $install_node"
node_version=$(node --version) || stop "$node_broken"
major=${node_version#v}
minor=${major#*.}
major=${major%%.*}
minor=${minor%%.*}
case $node_version in v*.*.*) ;; *) stop "$node_broken" ;; esac
case $major in '' | *[!0-9]*) stop "$node_broken" ;; esac
case $minor in '' | *[!0-9]*) stop "$node_broken" ;; esac
if ! { [ "$major" -eq 20 ] && [ "$minor" -ge 19 ]; } && ! { [ "$major" -eq 22 ] && [ "$minor" -ge 12 ]; } &&
    [ "$major" -le 22 ]; then
    stop "Node.js $node_version is not supported: Test Buddy needs 20.19 or newer in version 20, or 22.12 or newer. \
$install_node"
fi
command -v npm >/dev/null || stop "npm was not found, although it comes with Node.js (Ubuntu and Debian have it in a \
package of its own:  sudo apt install npm). $install_node"

# ---- the four steps, the same as in setup.ps1

echo "1/4 Python environment (.venv)..."
if [ "$venv_exists" = no ]; then
    "$python" -m venv "$venv" || stop "creating the Python environment (.venv) failed."
fi
echo "    Warning blocks marked !! that say 'Editable installation' are expected in this step and harmless."
# Exact, hash-checked versions from the lockfile (requirements/README.md), pip itself included.
"$venv_python" "$root/requirements/install.py" web --quiet || stop "installing the Python packages failed."

echo "2/4 Test browser for website testing (Chromium from Playwright, about 440 MB, once)..."
selenium="Devices & settings > Website tests run with > Selenium"
browser_problem=''
if ! "$venv_python" -m playwright install chromium; then
    browser_problem="The test browser was not downloaded (step 2/4). Before you run a website test, run this setup \
again, or choose $selenium."
    warn "The Playwright browser could not be downloaded (blocked network?). Website tests can still run with Selenium \
and the Chrome, Edge or Firefox on this computer: $selenium."
# A downloaded browser may still not start: Linux systems often lack libraries it needs.
elif ! "$venv_python" -c "
import sys
from playwright.sync_api import sync_playwright
try:
    with sync_playwright() as p:
        p.chromium.launch().close()
except Exception as e:
    sys.exit(str(e))
"; then
    browser_problem="The test browser was downloaded but does not start (step 2/4)."
    if [ "$system" = Linux ]; then
        browser_problem="$browser_problem It probably needs system libraries. On Ubuntu or Debian, install them with \
this command (it asks for your administrator password):
  .venv/bin/python -m playwright install-deps chromium
On another Linux, install the libraries named in step 2/4 with your system's package manager."
    fi
    browser_problem="$browser_problem
You can also choose $selenium."
    warn "$browser_problem"
fi

echo "3/4 Web interface packages..."
# ci, not install: exactly the versions in package-lock.json, which it never changes. It replaces node_modules.
npm ci --prefix "$frontend" --no-fund --no-audit || stop "installing the web interface packages (npm ci) failed."
echo "4/4 Building the web interface..."
npm run build --prefix "$frontend" || stop "building the web interface failed."

# The commands of the Quick start in README.md. Only shown: setup sets no variable.
echo ""
echo "Done. Start Test Buddy with:"
echo '  export TB_WEB_PASSWORD="buddy123"'
echo '  export TB_PLAN_VARIABLES="TB_WEB_PASSWORD"'
echo '  .venv/bin/python -m testbuddy_web'
echo ""
echo "The two export lines are for the website example (a public demo password). If your plans use other variables, set and list those too."
echo "Next: create your account on the page that opens, then run the website example (README.md, Quick start, steps 5 to 7)."
[ -z "$browser_problem" ] || warn "$browser_problem"
