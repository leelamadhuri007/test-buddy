"""Commands shown in messages, written for the computer Test Buddy runs on: Windows, or macOS and Linux."""
import sys
from pathlib import Path


def python() -> str:
    """How to start the Python Test Buddy is installed in, from the Test Buddy folder. Never the full path: it can hold
    the user's name, and reports are shared. Outside the project's .venv (Docker, an own environment) it is python."""
    if Path(sys.prefix).name != ".venv":
        return "python"
    return ".venv\\Scripts\\python" if sys.platform == "win32" else ".venv/bin/python"


def set_variable(name: str) -> str:
    """The command that sets an environment variable, with ... for the value (never the value itself)."""
    return f'$env:{name} = "..."' if sys.platform == "win32" else f'export {name}="..."'
