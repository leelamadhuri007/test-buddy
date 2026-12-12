"""App files the web app may install on a phone: only files kept in its app folders.

    <data folder>/apps/<project id>/   the project's own apps (only that project's plans and recordings use them)
    <data folder>/apps/shared/         apps every project may use (and the App file setting, which admins set)

People put .apk (Android), .ipa (iPhone device) or .app (iPhone simulator, a folder) files there on the computer that
runs Test Buddy, then use the file name in a plan (app.path), in the recorder or in Settings. Any other path on the
server is refused, whoever wrote the plan: the real path is worked out first (so ../ and links cannot leave the
folder), the file must be an app, and the answer is the same whether a file elsewhere exists or not. Device-cloud
apps (PRIVATE:app.apk, a key in the cloud's own storage) are not files here and are passed on unchanged.
The command line (python -m testbuddy) runs on your own computer and is not limited by this.
"""
from __future__ import annotations

import dataclasses
import os
from pathlib import Path

from testbuddy.cloud import is_repository_key

SHARED = "shared"
SUFFIXES = (".apk", ".ipa", ".app")
ZIP_MAGIC = b"PK\x03\x04"                        # .apk and .ipa are zip files


class AppFileError(ValueError):
    """The app file is not one Test Buddy may install."""


def folders(apps_root: Path, project_id: int | None) -> list[Path]:
    """The folders this project may install from (the project's own, then the shared one); made if missing."""
    out = ([apps_root / str(int(project_id))] if project_id else []) + [apps_root / SHARED]
    for f in out:
        f.mkdir(parents=True, exist_ok=True)
    return out


def _inside(path: Path, root: Path) -> bool:
    return path != root and root in path.parents


def _check_type(real: Path, root: Path, shown: str) -> None:
    suffix = real.suffix.lower()
    if suffix not in SUFFIXES:
        raise AppFileError(f"'{shown}' is not an app file: use an .apk (Android), .ipa (iPhone) or .app "
                           "(iPhone simulator).")
    if suffix == ".app":
        if not real.is_dir():
            raise AppFileError(f"'{shown}' is not an iPhone simulator app (an .app is a folder).")
        for top, dirs, files in os.walk(real, followlinks=False):          # links inside must stay inside
            for name in dirs + files:                  # (symlinks and Windows junctions: compare real locations)
                p = Path(top) / name
                if not _inside(p.resolve(), real):
                    raise AppFileError(f"'{shown}' links to files outside the app folder, so it is not used.")
        return
    if not real.is_file() or real.stat().st_size == 0:
        raise AppFileError(f"'{shown}' is empty or not a file.")
    with open(real, "rb") as f:
        if f.read(4) != ZIP_MAGIC:
            raise AppFileError(f"'{shown}' is not an {'Android' if suffix == '.apk' else 'iPhone'} app file.")


def checked(path: str, apps_root: Path, project_id: int | None, cloud: bool = False) -> str:
    """The real path of an allowed app file for this project ('' for none). Raises AppFileError otherwise."""
    path = (path or "").strip()
    if not path:
        return ""
    if cloud and is_repository_key(path):
        return path
    allowed = [f.resolve() for f in folders(Path(apps_root), project_id)]
    given = Path(path)
    candidates = [given] if given.is_absolute() else [f / given for f in allowed]
    for candidate in candidates:
        try:
            real = candidate.resolve(strict=True)
        except (OSError, RuntimeError):                   # missing, or a link loop
            continue
        root = next((f for f in allowed if _inside(real, f)), None)
        if root is None:
            continue
        _check_type(real, root, path)
        return str(real)
    shown = ", ".join(str(f) for f in allowed)
    raise AppFileError(f"The app file '{path}' is not in this project's app folders ({shown}). Put the .apk, .ipa "
                       "or .app there on the computer that runs Test Buddy and use its file name.")


def guard(driver_factory, apps_root: Path):
    """driver_factory, but app plans only ever get an allowed app file (settings['_project_id'] says whose)."""
    def make(plan, settings: dict):
        if plan.platform in ("android", "ios"):
            pid, cloud = settings.get("_project_id"), bool(settings.get("cloud"))
            if plan.app_path:
                plan = dataclasses.replace(plan, app_path=checked(plan.app_path, apps_root, pid, cloud))
            if settings.get("app_path"):
                settings = {**settings, "app_path": checked(settings["app_path"], apps_root, pid, cloud)}
        return driver_factory(plan, settings)
    return make
