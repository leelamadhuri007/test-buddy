"""Visual comparison: screens of a good run (baseline) vs. screens now (standard library only).

    python qa-tools/visual_diff.py <baseline-screens> <current-screens> [--out visual-diff.md]
                                           [--html visual-diff.html] [--ignore-top 0.05] [--ignore-bottom 0]

Both folders hold LiveDevice screens (NN.xml + NN.png), e.g. recordings/TC_x-screens from the last good validation
and from today. Each current screen is paired with the baseline screen that has the most elements in common (so
an extra step does not shift the pairs). Per pair it reports:
  - elements REMOVED / ADDED, TEXT CHANGED (same id, other text or description), MOVED / RESIZED (from the XML);
  - PIXELS: the share of the screenshot that changed and where (from the PNGs; status bar ignored by --ignore-top).
--html writes a side-by-side page with the changed areas boxed. Differences are findings for a person to judge
(expected change or a defect), never automatic failures. Dynamic content (dates, balances, adverts) shows up too.
"""
import argparse
import base64
import html
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from png_io import SIGNATURE, PngError, check, read_grey  # noqa: E402
from screens import elements, screen_files  # noqa: E402

CELL = 24          # px block size for the pixel comparison
CELL_DIFF = 14     # mean grey-level difference for a block to count as changed


def key(e):
    return ("id", e["id"]) if e["id"] else ("look", e["cls"], e["text"], e["desc"])


def name(e):
    return (f"id={e['id']}" if e["id"] else f"{e['cls']}") + (f" text='{e['text']}'" if e["text"] else "") + \
        (f" desc='{e['desc']}'" if e["desc"] else "")


def pair_screens(base, cur):
    pairs = []
    for c in cur:
        ck = {key(e) for e in c[1]}
        best = max(base, key=lambda b: len(ck & {key(e) for e in b[1]}) / max(len(ck | {key(e) for e in b[1]}), 1))
        overlap = len(ck & {key(e) for e in best[1]}) / max(len(ck | {key(e) for e in best[1]}), 1)
        pairs.append((best, c, overlap))
    return pairs


def xml_changes(old, new):
    out = []
    o = {key(e): e for e in old}
    n = {key(e): e for e in new}
    for k, e in o.items():
        if k not in n:
            # same id gone, but maybe the "look" key changed: report as text change when the id survives
            out.append(("REMOVED", name(e), "", e["bounds"]))
    for k, e in n.items():
        if k not in o:
            out.append(("ADDED", name(e), "", e["bounds"]))
            continue
        b = o[k]
        if k[0] == "id" and (b["text"] != e["text"] or b["desc"] != e["desc"]):
            out.append(("TEXT CHANGED", f"id={e['id']}", f"'{b['text'] or b['desc']}' -> '{e['text'] or e['desc']}'",
                        e["bounds"]))
        if b["bounds"] and e["bounds"]:
            (x1, y1, x2, y2), (a1, b1, a2, b2) = b["bounds"], e["bounds"]
            shift = max(abs((x1 + x2) - (a1 + a2)), abs((y1 + y2) - (b1 + b2))) / 2
            ow, oh, nw, nh = x2 - x1, y2 - y1, a2 - a1, b2 - b1
            if shift > 24:
                out.append(("MOVED", name(e), f"{shift:.0f} px", e["bounds"]))
            elif ow and oh and (abs(nw - ow) / ow > 0.2 or abs(nh - oh) / oh > 0.2):
                out.append(("RESIZED", name(e), f"{ow}x{oh} -> {nw}x{nh} px", e["bounds"]))
    return out


def pixel_changes(p1, p2, ignore_top, ignore_bottom):
    """-> (changed share 0..1, changed boxes in px, (width, height)) or (None, message, None)."""
    with open(p1, "rb") as f1, open(p2, "rb") as f2:
        data = f1.read()
        if data == f2.read():
            check(data)                     # two identical files that are not PNG images are not "no change"
            return 0.0, [], None
    w1, h1, g1 = read_grey(p1)
    w2, h2, g2 = read_grey(p2)
    if (w1, h1) != (w2, h2):
        return None, f"different screenshot sizes ({w1}x{h1} vs {w2}x{h2}): different device?", None
    top, bottom = int(h1 * ignore_top), int(h1 * (1 - ignore_bottom))
    cols, rows = (w1 + CELL - 1) // CELL, (h1 + CELL - 1) // CELL
    changed = set()
    for cy in range(rows):
        y0 = cy * CELL
        if y0 < top or y0 >= bottom:
            continue
        for cx in range(cols):
            x0 = cx * CELL
            tot = n = 0
            for y in range(y0, min(y0 + CELL, h1), 3):
                base = y * w1
                for x in range(x0, min(x0 + CELL, w1), 3):
                    tot += abs(g1[base + x] - g2[base + x])
                    n += 1
            if n and tot / n > CELL_DIFF:
                changed.add((cx, cy))
    usable = cols * max(1, (bottom - top) // CELL)
    # merge touching changed blocks into boxes
    boxes, todo = [], set(changed)
    while todo:
        stack = [todo.pop()]
        xs, ys = [], []
        while stack:
            cx, cy = stack.pop()
            xs.append(cx)
            ys.append(cy)
            for nb in ((cx + 1, cy), (cx - 1, cy), (cx, cy + 1), (cx, cy - 1)):
                if nb in todo:
                    todo.remove(nb)
                    stack.append(nb)
        boxes.append((min(xs) * CELL, min(ys) * CELL, min((max(xs) + 1) * CELL, w1), min((max(ys) + 1) * CELL, h1)))
    return len(changed) / usable, boxes, (w1, h1)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("baseline")
    p.add_argument("current")
    p.add_argument("--out")
    p.add_argument("--html")
    p.add_argument("--ignore-top", type=float, default=0.05)
    p.add_argument("--ignore-bottom", type=float, default=0.0)
    a = p.parse_args()
    base = [(f, elements(f)) for f in screen_files(a.baseline)]
    cur = [(f, elements(f)) for f in screen_files(a.current)]
    if not base or not cur:
        sys.exit("Both folders need screen XML files (NN.xml).")

    lines = ["# Visual comparison", "", f"Baseline: `{a.baseline}`  ", f"Current: `{a.current}`", "",
             "| Current screen | Baseline screen | Change | Element | Detail |", "|---|---|---|---|---|"]
    cards, total = [], 0
    for (bf, bels), (cf, cels), overlap in pair_screens(base, cur):
        changes = xml_changes(bels, cels) if overlap > 0 else [("NO MATCH", "", "no baseline screen looks like this one",
                                                                None)]
        bp, cp = bf[:-4] + ".png", cf[:-4] + ".png"
        boxes, size = [], None
        if os.path.exists(bp) and os.path.exists(cp):
            try:
                share, boxes, size = pixel_changes(bp, cp, a.ignore_top, a.ignore_bottom)
                if share is None:
                    changes.append(("PIXELS", "", boxes, None))
                    boxes = []
                elif share > 0:
                    changes.append(("PIXELS", "", f"{share:.1%} of the screen changed in {len(boxes)} area(s)", None))
            except (PngError, OSError, ValueError) as e:
                changes.append(("PIXELS", "", f"screenshot not compared: {e}", None))
        else:
            changes.append(("PIXELS", "", "no screenshot pair (XML compared only)", None))
        real = [c for c in changes if not (c[0] == "PIXELS" and c[2].startswith("no screenshot"))]
        total += len(real)
        cn, bn = os.path.basename(cf), os.path.basename(bf)
        if not real:
            lines.append(f"| {cn} | {bn} | no change | | |")
        for kind, el, detail, _ in changes:
            lines.append(f"| {cn} | {bn} | {kind} | `{el}` | {detail} |" if el else f"| {cn} | {bn} | {kind} | | {detail} |")
        if a.html:
            cards.append((bf, cf, bp, cp, changes, boxes, size))
    lines += ["", f"RESULT: {total} difference(s) on {len(cur)} screen(s). Judge each: expected change or defect?"]
    text = "\n".join(lines) + "\n"
    if a.out:
        with open(a.out, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    if a.html:
        write_html(a.html, cards)
        print(f"HTML: {os.path.abspath(a.html)}")
    print(text)


def screen_size(xml_path):
    """Screen size in px: the Android root width/height, else the largest element (iOS points)."""
    import xml.etree.ElementTree as ET
    root = ET.parse(xml_path).getroot()
    if root.get("width") and root.get("height"):
        return int(root.get("width")), int(root.get("height"))
    els = [e["bounds"] for e in elements(xml_path) if e["bounds"]]
    return (max((b[2] for b in els), default=1080), max((b[3] for b in els), default=2340))


def write_html(path, cards):
    parts = []
    for bf, cf, bp, cp, changes, boxes, size in cards:
        w, h = size or screen_size(cf)
        marks = list(boxes) + [c[3] for c in changes if c[3] and c[0] != "REMOVED"]
        overlay = "".join(f'<div class="box" style="left:{100 * b[0] / w:.2f}%;top:{100 * b[1] / h:.2f}%;'
                          f'width:{100 * (b[2] - b[0]) / w:.2f}%;height:{100 * (b[3] - b[1]) / h:.2f}%"></div>'
                          for b in marks)

        def img(p_, label, extra=""):
            if os.path.exists(p_):
                with open(p_, "rb") as f_:
                    data = f_.read()
                if not data.startswith(SIGNATURE):
                    return f'<figure><div class="noimg">not a PNG image</div><figcaption>{label}</figcaption></figure>'
                src = "data:image/png;base64," + base64.b64encode(data).decode()   # one self-contained file
                return f'<figure><div class="shot"><img src="{src}" alt="{label}">{extra}</div><figcaption>{label}</figcaption></figure>'
            return f'<figure><div class="noimg">no screenshot</div><figcaption>{label}</figcaption></figure>'
        rows = "".join(f"<li><b>{html.escape(k)}</b> {html.escape(el)} {html.escape(str(d))}</li>"
                       for k, el, d, _ in changes) or "<li>no change</li>"
        parts.append(f'<section><h2>{html.escape(os.path.basename(cf))} vs baseline {html.escape(os.path.basename(bf))}'
                     f'</h2><div class="pair">{img(bp, "Baseline")}{img(cp, "Current", overlay)}</div><ul>{rows}</ul></section>')
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Visual comparison</title><style>
body{font:14px system-ui,Segoe UI,sans-serif;margin:24px;color:#191919;background:#f6f6f6}
@media (prefers-color-scheme:dark){body{color:#efefef;background:#191919}}
section{margin-bottom:32px}.pair{display:flex;gap:16px;flex-wrap:wrap}figure{margin:0}
.shot{position:relative;width:260px}.shot img{width:100%;display:block;border:1px solid #c2c2c2}
.box{position:absolute;border:2px solid #dc3c3d;background:rgba(220,60,61,.12)}
.noimg{width:260px;height:120px;display:flex;align-items:center;justify-content:center;border:1px dashed #9c9c9c}
figcaption{font-size:12px;color:#666;margin-top:4px}
</style></head><body><h1>Visual comparison</h1><p>Red boxes: areas that changed (pixels) and elements that were added,
moved or changed. Removed elements are listed below each pair.</p>""" + "".join(parts) + "</body></html>\n")


if __name__ == "__main__":
    main()
