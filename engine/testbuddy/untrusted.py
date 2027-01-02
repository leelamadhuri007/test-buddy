"""Reading JSON and YAML that somebody else wrote, without letting a small file use up the computer.

Nesting is limited, and YAML shortcuts (&name / *name) may repeat only so much text: a 300-character file can
otherwise stand for gigabytes. Dates stay text, as in JSON (a plan is saved as JSON, which has no dates).
"""
from __future__ import annotations

import json

MAX_DEPTH = 100                     # levels of lists and objects inside each other
MAX_REPEATED = 1_000_000            # characters that YAML shortcuts may add to what the file itself holds


class TooComplex(ValueError):
    """The file is nested too deeply or repeats itself too much. The message says which."""


_DEEP = f"The file is nested too deeply (more than {MAX_DEPTH} levels)."
_LOOP = "The file contains itself in a loop (a YAML shortcut, *name, inside its own &name)."
_REPEATS = "The file repeats itself too much through YAML shortcuts (*name). Write those parts out instead."


def load_json(text: str):
    """json.loads with a nesting limit."""
    try:
        data = json.loads(text)
    except RecursionError:
        raise TooComplex(_DEEP) from None
    level = [data]
    for _ in range(MAX_DEPTH):
        level = [c for v in level if isinstance(v, (dict, list)) for c in (v.values() if isinstance(v, dict) else v)]
        if not level:
            return data
    raise TooComplex(_DEEP)


def load_yaml(text: str) -> list:
    """Every document in this YAML text. Raises ImportError without PyYAML, yaml.YAMLError or TooComplex."""
    import yaml

    class Loader(yaml.SafeLoader):
        depth = 0

        def compose_node(self, parent, index):       # refused while reading, before Python's own limit is near
            self.depth += 1
            if self.depth > MAX_DEPTH:
                raise TooComplex(_DEEP)
            try:
                return super().compose_node(parent, index)
            finally:
                self.depth -= 1

    for tag in ("timestamp", "binary"):
        Loader.add_constructor(f"tag:yaml.org,2002:{tag}", yaml.SafeLoader.construct_yaml_str)
    Loader.add_constructor("tag:yaml.org,2002:set", yaml.SafeLoader.construct_yaml_map)
    loader = Loader(text)
    try:
        docs = []
        while loader.check_node():
            node = loader.get_node()
            _check_repeats(node)                     # before the data is built
            docs.append(loader.construct_document(node))
        return docs
    finally:
        loader.dispose()


def _check_repeats(root) -> None:
    """Refuse loops, and shortcuts that stand for too much text or too many levels. Each node is visited once."""
    done: dict[int, tuple[int, int]] = {}            # node -> (characters, levels) with its shortcuts written out
    open_nodes: set[int] = set()
    own = 0
    stack = [(root, False)]
    while stack:
        node, children_done = stack.pop()
        key = id(node)
        if key in done:
            continue
        value = node.value
        children = [] if isinstance(value, str) else [
            c for v in value for c in (v if isinstance(v, tuple) else (v,))]
        size = 1 + (len(value) if isinstance(value, str) else 0)
        if children_done:
            open_nodes.discard(key)
            size += sum(done[id(c)][0] for c in children)
            levels = 1 + max((done[id(c)][1] for c in children), default=0)
            if levels > MAX_DEPTH:
                raise TooComplex(_DEEP)
            done[key] = (size, levels)
            continue
        if key in open_nodes:
            raise TooComplex(_LOOP)
        own += size
        open_nodes.add(key)
        stack.append((node, True))
        stack.extend((c, False) for c in children)
    if done[id(root)][0] - own > MAX_REPEATED:
        raise TooComplex(_REPEATS)
