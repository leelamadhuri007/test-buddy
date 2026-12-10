"""Reads a .env file (NAME=value per line) into the environment, without replacing variables already set.

Looked for in the current folder, or at TB_ENV_FILE. .env is in .gitignore: keys in it stay on this computer.
See .env.example at the top of the repository for every setting."""
from __future__ import annotations

import os
from pathlib import Path


def load_env(path: str | Path | None = None) -> list[str]:
    """Returns the names it set (never the values)."""
    f = Path(path or os.environ.get("TB_ENV_FILE") or ".env")
    if not f.is_file():
        return []
    names = []
    for line in f.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        name = name.strip().removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if name and name not in os.environ and value:
            os.environ[name] = value
            names.append(name)
    return names
