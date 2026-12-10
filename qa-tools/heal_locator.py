"""Locator healing (suggest mode): a locator no longer finds its element -> propose the element it most likely means.

    python qa-tools/heal_locator.py <locator> --screens <folder or NN.xml> [--screens ...]
                                            [--old-screens <folder>] [--hint "Back"] [--top 5]

<locator>       the broken locator as the page class has it: btn_back, id=btn_back, text=Continue, desc=Back
--screens       screens where the element should be NOW: a fresh `screen` on the device after the failure
                (live-session/screens/), or the recordings of a recent validation
--old-screens   optional: screens from when the locator still worked (an older recording). The element's old text,
                description, type and position are then used to find it again: the most reliable way.
--hint          optional: words you see on the element (its label), e.g. "Back"

Nothing is changed. It prints ranked candidates with the locator to use, the screen it was seen on, and why.
A person (or Copilot with your OK) updates the page class; then run the scenario again to prove the fix.
"""
import argparse
import difflib
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from screens import best_locator, elements, matches, parse_locator, screen_files  # noqa: E402


def words(s):
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", s or "")
    return {w for w in re.split(r"[^a-z0-9]+", s.lower()) if w and w not in ("btn", "button", "txt", "img", "iv",
                                                                             "tv", "et", "id", "view", "lbl")}


def sim(a, b):
    if not a or not b:
        return 0.0
    wa, wb = words(a), words(b)
    overlap = len(wa & wb) / max(len(wa | wb), 1) if wa and wb else 0.0
    return max(overlap, difflib.SequenceMatcher(None, a.lower(), b.lower()).ratio() * 0.8)


def center(b):
    return ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2) if b else None


def score(el, value, old, hint):
    reasons, s = [], 0.0
    v = max(sim(value, el["id"]), sim(value, el["text"]), sim(value, el["desc"]))
    if v > 0.3:
        s += v * 3
        reasons.append(f"name looks like '{value}' ({v:.0%})")
    if hint:
        h = max(sim(hint, el["text"]), sim(hint, el["desc"]), sim(hint, el["id"]))
        if h > 0.5:
            s += h * 3
            reasons.append(f"label matches '{hint}'")
    if old:
        for k, label in (("text", "same text"), ("desc", "same description")):
            if old[k] and old[k] == el[k]:
                s += 3
                reasons.append(f"{label} as before ('{old[k]}')")
        if old["cls"] == el["cls"]:
            s += 1
            reasons.append(f"same type ({el['cls']})")
        c1, c2 = center(old["bounds"]), center(el["bounds"])
        if c1 and c2:
            d = ((c1[0] - c2[0]) ** 2 + (c1[1] - c2[1]) ** 2) ** 0.5
            if d < 150:
                s += 2 * (1 - d / 150)
                reasons.append("same place on the screen")
    if el["clickable"]:
        s += 0.3
    return s, reasons


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("locator")
    p.add_argument("--screens", action="append", required=True)
    p.add_argument("--old-screens")
    p.add_argument("--hint", default="")
    p.add_argument("--top", type=int, default=5)
    a = p.parse_args()
    kind, value = parse_locator(a.locator)
    if kind == "xpath":
        sys.exit("xpath locators are not healed: replace the xpath with an id, text or desc locator from `screen`.")

    files = [f for s in a.screens for f in screen_files(s)]
    if not files:
        sys.exit("No screen XML files found in --screens.")
    screens = {f: elements(f) for f in files}

    found = [f for f, els in screens.items() if any(matches(e, kind, value) for e in els)]
    print(f"Locator: {kind}={value}")
    if found:
        print(f"FOUND on {len(found)} screen(s): " + ", ".join(os.path.relpath(f) for f in found[:5]))
        print("The locator still exists. The failure is more likely timing (element not loaded yet), the wrong screen,"
              " or a pop-up covering it: check the step before it and the wait, not the locator.")
        return

    old = None
    if a.old_screens:
        for f in screen_files(a.old_screens):
            hit = next((e for e in elements(f) if matches(e, kind, value)), None)
            if hit:
                old = hit
                print(f"Old element (from {os.path.relpath(f)}): {hit['cls']} text='{hit['text']}' "
                      f"desc='{hit['desc']}' bounds={hit['bounds']}")
                break
        if not old:
            print("(The locator is not in --old-screens either: matching by name and hint only.)")

    cands = []
    for f, els in screens.items():
        for e in els:
            s, why = score(e, value, old, a.hint)
            if s >= 1.0:
                cands.append((s, e, why, best_locator(e, els)))
    cands.sort(key=lambda c: -c[0])
    seen, shown = set(), 0
    print(f"NOT FOUND on {len(files)} screen(s). Candidates (best first):")
    for s, e, why, loc in cands:
        if loc in seen:
            continue
        seen.add(loc)
        shown += 1
        conf = "high" if s >= 5 else "medium" if s >= 3 else "low"
        print(f"  {shown}. {loc:<32} confidence {conf:<6} {e['cls']} text='{e['text']}' desc='{e['desc']}'  "
              f"[{os.path.relpath(e['file'])}]")
        print(f"     why: {'; '.join(why) or 'weak match'}")
        if shown >= a.top:
            break
    if not shown:
        print("  none. Take a fresh `screen` on the page where the step fails and run this again on it, or give --hint.")
    else:
        print("Check the top candidate on the device (check <locator>) before changing the page class.")


if __name__ == "__main__":
    main()
