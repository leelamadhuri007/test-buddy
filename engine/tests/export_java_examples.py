"""CI helper: export every example plan to the Java formats of its own platform, so `mvn test-compile` can check them.

Usage (from engine/): python tests/export_java_examples.py OUT_DIR

Unlike the old shell loop (which tried every Java format on every plan and ignored all errors with `|| true`), a
format that fits the plan must export: any error fails the build. Plans whose platform has no Java format (API
plans) are listed as skipped, by name, so nothing is skipped silently.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from testbuddy.export import FORMATS, ExportError, export_plan

JAVA = {k for k, v in FORMATS.items() if v["ext"] == "java"}


def platforms_of(data: dict) -> set[str]:
    plans = data.get("plans") if isinstance(data.get("plans"), list) else [data]
    return {(p.get("platform") or (p.get("app") or {}).get("platform") or "android").lower() for p in plans}


def main(out_dir: str) -> int:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    problems, written, skipped = [], 0, []
    for f in sorted(Path("examples").glob("*.json")):
        data = json.loads(f.read_text(encoding="utf-8"))
        fmts = sorted(k for k in JAVA if FORMATS[k]["platform"] in platforms_of(data))
        if not fmts:
            skipped.append(f.name)
            continue
        for fmt in fmts:
            try:
                name, code = export_plan(data, fmt, base_dir=f.parent)
            except ExportError as e:
                problems.append(f"{f.name} -> {fmt}: {e}")
                continue
            (out / name).write_text(code, encoding="utf-8")
            written += 1
            print(f"exported {f.name} -> {fmt}: {name}")
    if skipped:
        print("no Java format for these plans' platform (not exported):", ", ".join(skipped))
    for p in problems:
        print("EXPORT FAILED:", p, file=sys.stderr)
    if not written:
        print("EXPORT FAILED: nothing was exported", file=sys.stderr)
    return 1 if problems or not written else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "tests/java-export/src/test/java"))
