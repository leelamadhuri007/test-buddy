"""Shared helpers: read saved LiveDevice screens (screens/NN.xml, Android or iOS) into simple element records."""
import os
import re
import xml.etree.ElementTree as ET


def screen_files(path):
    """Every .xml screen under a folder (or the file itself), sorted."""
    if os.path.isfile(path):
        return [path]
    return sorted(os.path.join(r, f) for r, _, fs in os.walk(path) for f in fs if f.endswith(".xml"))


def _bounds(s):
    m = re.match(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]", s or "")
    return tuple(int(m.group(i)) for i in range(1, 5)) if m else None


def elements(path):
    """List of dicts: platform, cls, id (short), text, desc, clickable, bounds (x1, y1, x2, y2) or None, file."""
    root = ET.parse(path).getroot()
    ios = root.tag == "AppiumAUT" or root.tag.startswith("XCUIElementType")
    out = []
    for e in root.iter():
        a = e.attrib
        if ios:
            if "type" not in a and not e.tag.startswith("XCUIElementType"):
                continue
            if a.get("visible") == "false":
                continue
            cls = (a.get("type") or e.tag).replace("XCUIElementType", "")
            name, label = a.get("name", ""), a.get("label", "")
            try:
                x, y, w, h = (int(float(a.get(k, 0))) for k in ("x", "y", "width", "height"))
                b = (x, y, x + w, y + h)
            except ValueError:
                b = None
            rec = {"platform": "iOS", "cls": cls, "id": "" if name == label else name, "text": label or "",
                   "desc": "", "clickable": cls in ("Button", "Cell", "Link", "Switch", "TextField",
                                                     "SecureTextField", "SearchField", "Tab", "Icon"),
                   "bounds": b, "file": path}
        else:
            if "class" not in a:
                continue
            if a.get("displayed") == "false":
                continue
            rid = a.get("resource-id", "")
            rec = {"platform": "Android", "cls": a.get("class", "").split(".")[-1],
                   "id": rid.split(":id/")[-1], "text": a.get("text", ""), "desc": a.get("content-desc", ""),
                   "clickable": a.get("clickable") == "true", "bounds": _bounds(a.get("bounds")), "file": path}
        if rec["id"] or rec["text"] or rec["desc"]:
            out.append(rec)
    return out


def parse_locator(loc):
    """'id=btn_back|2' -> ('id', 'btn_back'). A bare value or "com.x:id/btn" counts as an id."""
    loc = (loc or "").strip().strip('"')
    loc = re.sub(r"\|\d+$", "", loc)
    m = re.match(r"(id|text|textcontains|desc|xpath)=(.*)$", loc)
    kind, value = (m.group(1), m.group(2)) if m else ("id", loc)
    if kind == "id":
        value = value.split(":id/")[-1]
    return kind, value


def matches(el, kind, value):
    if kind == "id":
        return el["id"] == value
    if kind == "text":
        return el["text"] == value
    if kind == "textcontains":
        return value in el["text"]
    if kind == "desc":
        return el["desc"] == value
    return False


def best_locator(el, same_screen):
    """The locator LiveDevice would use for this element: a unique id, else text, else desc."""
    for kind in ("id", "text", "desc"):
        v = el[kind]
        if v and sum(1 for o in same_screen if o[kind] == v) == 1:
            return f"{kind}={v}"
    for kind in ("id", "text", "desc"):
        if el[kind]:
            n = [o for o in same_screen if o[kind] == el[kind]].index(el) + 1
            return f"{kind}={el[kind]}|{n}"
    return ""
