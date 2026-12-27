"""Literal Rails names, conventional inflections and file paths."""

import re

from .discovery import children, field, text
from .rails_params import name_of

_CONSTANT = re.compile(r"[A-Z]\w*(?:::[A-Z]\w*)*", re.ASCII)
_PATH = re.compile(r"[a-z]\w*(?:/[a-z]\w*)*", re.ASCII)


def singularize(name):
    """Conventional English nouns only. No application inflections are loaded."""
    stem, sep, word = name.rpartition("_")
    singular = {
        "people": "person",
        "children": "child",
        "men": "man",
        "women": "woman",
        "indices": "index",
        "matrices": "matrix",
        "analyses": "analysis",
    }.get(word)
    if not singular:
        for suffix, replacement in (
            (r"(ss|us|is|news|series|species)$", r"\1"),
            (r"([^aeiou])ies$", r"\1y"),
            (r"(status|alias|bus|ss|sh|ch|x|z)es$", r"\1"),
            (r"s$", ""),
        ):
            singular, matched = re.subn(suffix, replacement, word)
            if matched:
                break
    return stem + sep + singular


def classify(name):
    return "".join(word.capitalize() for word in singularize(name).split("_"))


def _path(name):
    joined = name.replace("::", "/")
    split = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", joined)
    return re.sub(r"([a-z\d])([A-Z])", r"\1_\2", split).lower()


def _name(node):
    if node and node.type in ("bare_string", "bare_symbol"):
        return text(node) if re.fullmatch(r"[a-z_]\w*", text(node)) else ""
    return name_of(node) or ""


def literal_names(value):
    if value is None:
        return []
    if value.type in ("array", "symbol_array", "string_array"):
        return [_name(item) for item in children(value)]
    return [_name(value)]


def _definitions(root, namespace="", depth=0):
    """Only open class and module bodies, never nested method bodies."""
    if depth >= 16:
        return
    for node in children(root):
        if node.type in ("class", "module"):
            name = text(field(node, "name"))
            full = name[2:] if name.startswith("::") else namespace + name
            yield full, node, namespace
            yield from _definitions(field(node, "body"), full + "::", depth + 1)
