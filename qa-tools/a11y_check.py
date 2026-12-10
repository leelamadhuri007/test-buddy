"""Basic accessibility check of saved screens (LiveDevice screens/NN.xml, Android or iOS). Standard library only.

    python qa-tools/a11y_check.py <screens-folder-or-xml> [--out report.md] [--density 2.75]

Checks every visible element a user can tap:
  NO LABEL      no text / content-desc (Android) or no label (iOS): a screen reader (TalkBack / VoiceOver) cannot
                name it. Typical: icon buttons.
  SMALL TARGET  smaller than 48 x 48 dp (Android, using --density px per dp; 2.75 fits most current phones)
                or 44 x 44 pt (iOS). Hard to tap.
  SAME LABEL    two different tappable elements on one screen with the same label: confusing for screen readers.
This is a quick screen-level check, not a full accessibility audit (no contrast, focus order or dynamic text).
"""
import argparse
import os
import re
import sys
import xml.etree.ElementTree as ET

ANDROID_TAPPABLE_CLASSES = ("Button", "ImageButton", "ImageView", "CheckBox", "Switch", "RadioButton", "EditText",
                            "ToggleButton", "Spinner")
IOS_TAPPABLE = {"Button", "Cell", "Link", "Switch", "TextField", "SecureTextField", "SearchField", "TextView",
                "SegmentedControl", "Slider", "Stepper", "Tab", "MenuItem", "Icon"}


def bounds(s):
    m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", s or "")
    return (int(m.group(3)) - int(m.group(1)), int(m.group(4)) - int(m.group(2))) if m else None


def check_file(path, density):
    root = ET.parse(path).getroot()
    issues, labels = [], {}
    ios = "XCUIElementType" in ET.tostring(root, encoding="unicode")[:5000] or root.tag.startswith("XCUIElementType") \
        or root.tag == "AppiumAUT"
    for e in root.iter():
        a = e.attrib
        if ios:
            cls = (a.get("type") or e.tag).replace("XCUIElementType", "")
            if a.get("visible") == "false" or cls not in IOS_TAPPABLE:
                continue
            label = (a.get("label") or "").strip()
            name = a.get("name", "")
            ident = f"{cls} name={name!r}" if name else cls
            if not label and cls not in ("TextField", "SecureTextField", "SearchField", "TextView"):
                issues.append(("NO LABEL", ident, "no accessibility label"))
            try:
                w, h = float(a.get("width", 0)), float(a.get("height", 0))
                if 0 < w < 44 or 0 < h < 44:
                    issues.append(("SMALL TARGET", ident, f"{w:.0f} x {h:.0f} pt (min 44 x 44)"))
            except ValueError:
                pass
        else:
            cls = (a.get("class") or "").split(".")[-1]
            clickable = a.get("clickable") == "true"
            if a.get("displayed") == "false" or not (clickable or cls in ANDROID_TAPPABLE_CLASSES and clickable):
                continue
            label = (a.get("text") or a.get("content-desc") or "").strip()
            rid = (a.get("resource-id") or "").split(":id/")[-1]
            ident = f"{cls} id={rid}" if rid else cls
            if not label and cls != "EditText":
                issues.append(("NO LABEL", ident, "no text or content-desc"))
            if cls == "EditText" and not (a.get("text") or a.get("hint") or a.get("content-desc")):
                issues.append(("NO LABEL", ident, "input with no hint or content-desc"))
            b = bounds(a.get("bounds"))
            if b:
                min_px = 48 * density
                if 0 < b[0] < min_px or 0 < b[1] < min_px:
                    issues.append(("SMALL TARGET", ident,
                                   f"{b[0]} x {b[1]} px = {b[0] / density:.0f} x {b[1] / density:.0f} dp (min 48 x 48)"))
        if label:
            labels.setdefault(label.lower(), []).append(ident)
    for label, who in labels.items():
        if len(set(who)) > 1:
            issues.append(("SAME LABEL", ", ".join(sorted(set(who))), f"all labelled {label!r}"))
    return ("iOS" if ios else "Android"), issues


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("path")
    p.add_argument("--out")
    p.add_argument("--density", type=float, default=2.75)
    a = p.parse_args()
    files = [a.path] if os.path.isfile(a.path) else sorted(
        os.path.join(r, f) for r, _, fs in os.walk(a.path) for f in fs if f.endswith(".xml"))
    if not files:
        sys.exit(f"No screen XML files in {a.path}")
    lines = ["# Accessibility check", "", f"Screens: {len(files)} (from `{a.path}`). Quick check: labels, tap target "
             "size, duplicate labels. Not a full audit.", "", "| Screen | Platform | Issue | Element | Detail |",
             "|---|---|---|---|---|"]
    seen, total = set(), 0
    for f in files:
        try:
            platform, issues = check_file(f, a.density)
        except ET.ParseError as e:
            lines.append(f"| {os.path.basename(f)} | ? | UNREADABLE | | {e} |")
            continue
        for kind, el, detail in issues:
            key = (kind, el, detail)
            if key in seen:
                continue                      # the same element on several screens: report it once
            seen.add(key)
            total += 1
            lines.append(f"| {os.path.relpath(f, a.path) if os.path.isdir(a.path) else os.path.basename(f)} | "
                         f"{platform} | {kind} | `{el}` | {detail} |")
    lines += ["", f"RESULT: {total} issue(s) on {len(files)} screen(s)."]
    text = "\n".join(lines) + "\n"
    if a.out:
        with open(a.out, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    print(text)


if __name__ == "__main__":
    main()
