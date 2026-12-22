"""Reads a screen (the page source XML from the device) into a simple list of elements, and builds the most
robust locator for an element. Used by the recorder (click on the screen -> a step) and by healing (an element was
not found -> what on this screen is most likely the same thing). Android UiAutomator2 and iOS XCUITest formats.

iOS: rid is the element's name (its accessibility identifier, or its label when the app sets no identifier), text
its label (for text fields: the typed value), desc its label; positions are in points."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, replace

from .redact import mask_known

_BOUNDS = re.compile(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")


@dataclass
class Element:
    order: int                  # position in the screen's element tree (Appium returns matches in this order)
    cls: str                    # e.g. android.widget.Button
    rid: str                    # resource id, full (com.app:id/loginBtn)
    text: str
    desc: str                   # content-desc (accessibility label)
    x1: int
    y1: int
    x2: int
    y2: int
    clickable: bool
    password: bool
    editable: bool
    scrollable: bool
    testid: str = ""            # websites: data-testid
    hint: str = ""              # text fields: the hint shown while empty (Android 8+)

    @property
    def ios(self) -> bool:
        return self.cls.startswith("XCUIElementType")

    @property
    def short_id(self) -> str:
        return self.rid.split(":id/", 1)[-1] if self.rid else ""

    @property
    def area(self) -> int:
        return max(0, self.x2 - self.x1) * max(0, self.y2 - self.y1)

    def contains(self, x: float, y: float) -> bool:
        return self.x1 <= x < self.x2 and self.y1 <= y < self.y2

    def identifiable(self) -> bool:
        return bool(self.rid or self.text or self.desc or self.testid)

    def label(self) -> str:
        """Plain-English name for descriptions: the text or label people see, else a readable id."""
        name = self.text or self.desc or re.sub(r"(?<=[a-z])(?=[A-Z])|[_-]", " ", self.short_id or self.testid).strip()
        return name[:60]

    def to_dict(self) -> dict:
        d = asdict(self)
        d["short_id"] = self.short_id
        return d


IOS_TAPPABLE = {"Button", "Cell", "Link", "Switch", "Slider", "Stepper", "TextField", "SecureTextField", "SearchField",
                "TextView", "Tab", "SegmentedControl", "PickerWheel", "Key", "MenuItem", "Toggle", "Image", "Icon"}
IOS_EDITABLE = {"TextField", "SecureTextField", "SearchField", "TextView"}
IOS_SCROLLABLE = {"ScrollView", "Table", "CollectionView", "WebView"}


def _ios_element(node, order: int) -> Element | None:
    if node.get("visible") == "false":
        return None
    try:
        x, y = int(float(node.get("x", ""))), int(float(node.get("y", "")))
        w, h = int(float(node.get("width", ""))), int(float(node.get("height", "")))
    except ValueError:
        return None
    kind = (node.get("type") or node.tag).replace("XCUIElementType", "")
    label, value, name = node.get("label", ""), node.get("value", ""), node.get("name", "")
    password = kind == "SecureTextField"
    editable = kind in IOS_EDITABLE
    text = "" if password else (value if editable else (label or (value if kind == "StaticText" else "")))
    return Element(order=order, cls="XCUIElementType" + kind, rid=name, text=text, desc=label,
                   x1=x, y1=y, x2=x + w, y2=y + h,
                   clickable=kind in IOS_TAPPABLE and node.get("enabled", "true") == "true" and kind != "Image"
                   or (kind == "Image" and node.get("accessible") == "true" and bool(label)),
                   password=password, editable=editable, scrollable=kind in IOS_SCROLLABLE,
                   hint=node.get("placeholderValue", ""))


def hide(elements: list[Element], secrets) -> list[Element]:
    """The elements with these typed secrets hidden in what they show (ids and positions are kept)."""
    return [replace(e, **{k: mask_known(getattr(e, k), secrets) for k in ("text", "desc", "hint")})
            for e in elements] if secrets else elements


def parse(xml: str) -> list[Element]:
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return []
    out: list[Element] = []
    for node in root.iter():
        if node.tag.startswith("XCUIElementType"):
            if node.tag in ("XCUIElementTypeApplication", "XCUIElementTypeWindow"):
                continue                                   # the app and window frames: never a target
            e = _ios_element(node, len(out))
            if e:
                out.append(e)
            continue
        m = _BOUNDS.match(node.get("bounds", ""))
        if not m:
            continue
        x1, y1, x2, y2 = map(int, m.groups())
        password = node.get("password") == "true"
        out.append(Element(order=len(out), cls=node.get("class", node.tag), rid=node.get("resource-id", ""),
                           text="" if password else node.get("text", ""),           # never read a password
                           desc=node.get("content-desc", ""), x1=x1, y1=y1, x2=x2, y2=y2,
                           clickable=node.get("clickable") == "true", password=password,
                           editable="EditText" in node.get("class", node.tag) or node.get("editable") == "true",
                           scrollable=node.get("scrollable") == "true", testid=node.get("testid", ""),
                           hint=node.get("hint", "")))
    return out


def element_at(elements: list[Element], x: float, y: float) -> Element | None:
    """The element a person most likely meant when clicking at (x, y): the smallest identifiable one there."""
    hits = [e for e in elements if e.contains(x, y) and e.area > 0 and e.identifiable()]
    if not hits:
        return None
    return min(hits, key=lambda e: (e.area, -e.order))


def best_locator(el: Element, elements: list[Element], app_package: str = "") -> str:
    """The most stable locator for el: id, else text, else accessibility label; |n only when needed."""
    candidates = []
    if el.testid:
        candidates.append(("testid", el.testid, [e for e in elements if e.testid == el.testid]))
    if el.rid and not (el.ios and el.rid in (el.desc, el.text)):    # iOS: a name that is only the label is no id
        same_pkg = el.ios or not app_package or el.rid.startswith(app_package + ":id/")
        value = el.short_id if same_pkg else el.rid
        candidates.append(("id", value, [e for e in elements if e.rid == el.rid]))
    if el.text and len(el.text) <= 80 and "\n" not in el.text:
        candidates.append(("text", el.text, [e for e in elements if e.text == el.text]))
    if el.desc and len(el.desc) <= 80:
        candidates.append(("desc", el.desc, [e for e in elements if e.desc == el.desc]))
    for kind, value, same in candidates:                    # a unique match wins
        if len(same) == 1:
            return f"{kind}={value}"
    if candidates:                                          # otherwise the first kind with its position
        kind, value, same = candidates[0]
        index = [e.order for e in same].index(el.order) + 1
        return f"{kind}={value}" + (f"|{index}" if index > 1 or len(same) > 1 else "")
    raise ValueError("this element has no id, text or label to find it by")


def locator_matches(locator: str, elements: list[Element], app_package: str = "") -> list[Element]:
    """Elements of this screen that a locator would find (same rules as the Android driver, without xpath)."""
    from .locators import parse_locator
    loc = parse_locator(locator)
    v = loc.value
    if loc.kind == "id":
        full = v if ":id/" in v else (f"{app_package}:id/{v}" if app_package else None)
        found = [e for e in elements if (e.rid == v if e.ios else e.rid == full if full else e.short_id == v)]
    elif loc.kind == "text":
        found = [e for e in elements if e.text == v or (e.ios and e.desc == v)]
    elif loc.kind == "textcontains":
        found = [e for e in elements if v in e.text or (e.ios and v in e.desc)]
    elif loc.kind == "desc":
        found = [e for e in elements if e.desc == v]
    elif loc.kind == "testid":
        found = [e for e in elements if e.testid == v]
    else:
        return []
    return found[loc.index - 1: loc.index] if len(found) >= loc.index else []
