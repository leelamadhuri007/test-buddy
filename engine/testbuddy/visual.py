"""Visual comparison: compare a screenshot with the same step's screenshot from a baseline (a run a person marked
as "looks right"). Changed areas are boxed in red in a diff image.

The status bar (clock, battery) and the navigation bar always differ, so the top and bottom strips are ignored.
Needs Pillow (pip install pillow)."""
from __future__ import annotations

from pathlib import Path

METHOD_VERSION = 2          # bump when the comparison changes, so cached results are not reused
CHANGED_PERCENT = 0.5        # more than this share of pixels different = the screen changed
PIXEL_THRESHOLD = 40         # 0-255: smaller differences (anti-aliasing, compression) are ignored
CELL = 16                    # grid cell size used to group changed pixels into boxes


def compare(baseline: str | Path, current: str | Path, diff_out: str | Path | None = None,
            ignore_top: float = 0.045, ignore_bottom: float = 0.065) -> dict:
    """{changed, changed_percent, boxes [[x1,y1,x2,y2]...], size_changed, diff}"""
    from PIL import Image, ImageChops, ImageDraw

    base = Image.open(baseline).convert("RGB")
    cur = Image.open(current).convert("RGB")
    size_changed = base.size != cur.size
    if size_changed:
        cur = cur.resize(base.size)
    w, h = base.size
    top, bottom = int(h * ignore_top), int(h * (1 - ignore_bottom))

    r, g, b = ImageChops.difference(base, cur).split()       # per colour: a colour change of the same brightness
    strongest = ImageChops.lighter(ImageChops.lighter(r, g), b)  # (black -> orange) must count as a change too
    diff = strongest.point(lambda p: 255 if p > PIXEL_THRESHOLD else 0)
    mask = Image.new("L", base.size, 0)
    mask.paste(diff.crop((0, top, w, bottom)), (0, top))
    changed_pixels = mask.histogram()[255]
    area = w * max(1, bottom - top)
    percent = round(100 * changed_pixels / area, 2)

    boxes = _boxes(mask, w, h)
    if diff_out:
        shown = Image.blend(cur, Image.new("RGB", base.size, (255, 255, 255)), 0.55)
        red = Image.new("RGB", base.size, (220, 40, 40))
        shown.paste(red, (0, 0), mask)
        draw = ImageDraw.Draw(shown)
        line = max(3, w // 200)
        for x1, y1, x2, y2 in boxes:
            draw.rectangle((x1 - line, y1 - line, x2 + line, y2 + line), outline=(220, 40, 40), width=line)
        for y in (top, bottom):                                  # show the ignored strips
            draw.line((0, y, w, y), fill=(150, 150, 150), width=max(1, line // 2))
        shown.save(diff_out, optimize=True)
    return {"changed": percent > CHANGED_PERCENT or size_changed, "changed_percent": percent,
            "boxes": boxes, "size_changed": size_changed, "diff": str(diff_out) if diff_out else ""}


def _boxes(mask, w: int, h: int) -> list[list[int]]:
    """Group changed pixels into rectangles: mark grid cells with changes, join touching cells."""
    small = mask.resize((max(1, w // CELL), max(1, h // CELL)))       # average per cell
    gw, gh = small.size
    px = small.load()
    hot = {(x, y) for y in range(gh) for x in range(gw) if px[x, y] > 8}
    boxes, seen = [], set()
    for cell in sorted(hot):
        if cell in seen:
            continue
        stack, group = [cell], []
        seen.add(cell)
        while stack:
            cx, cy = stack.pop()
            group.append((cx, cy))
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    nb = (cx + dx, cy + dy)
                    if nb in hot and nb not in seen:
                        seen.add(nb)
                        stack.append(nb)
        if len(group) < 2:                                        # a single noisy cell
            continue
        xs, ys = [c[0] for c in group], [c[1] for c in group]
        boxes.append([min(xs) * w // gw, min(ys) * h // gh, (max(xs) + 1) * w // gw, (max(ys) + 1) * h // gh])
    return sorted(boxes, key=lambda b: (b[1], b[0]))[:30]
