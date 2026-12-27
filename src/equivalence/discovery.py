"""Read literal route registrations without booting the inspected applications."""

from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import tree_sitter_go
import tree_sitter_ruby
from tree_sitter import Language, Parser

from .link import resolve
from .model import Unsupported, require
from .route_keys import parse_endpoint, route_key
from .syntax import children, field, literal, text, walk

__all__ = [
    "Endpoint",
    "children",
    "discover",
    "field",
    "flag_overlaps",
    "go_route",
    "literal",
    "parse_endpoint",
    "route_key",
    "ruby_route",
    "startup_calls",
    "text",
    "walk",
]


@dataclass
class Endpoint:
    label: str
    language: str
    names: dict
    functions: dict
    handler: str
    references: dict
    locations: dict
    overlaps: bool = False
    active: bool = True


def ruby_route(call):
    verb = text(field(call, "method"))
    if verb not in ("get", "post", "put", "patch", "delete") or field(call, "receiver"):
        return
    args = children(field(call, "arguments"))
    if len(args) != 2 or text(field(args[1], "key")) != "to":
        return
    path = literal(args[0])
    owner, _, action = literal(field(args[1], "value")).partition("#")
    controller = "".join(word.capitalize() for word in owner.split("_")) + "Controller"
    return verb.upper(), path, controller, action


def startup_calls(top):
    """Accept only a straight-line prefix of registrations in package main."""
    if not any(
        n.type == "package_clause" and text(children(n)[0]) == "main"
        for n in children(top)
    ):
        return set()
    calls = set()
    for fn in children(top):
        if fn.type != "function_declaration" or text(field(fn, "name")) != "main":
            continue
        for block in children(field(fn, "body")):
            for stmt in children(block):
                if stmt.type != "expression_statement":
                    break
                call = children(stmt)[0]
                if (
                    call.type != "call_expression"
                    or text(field(call, "function")) != "http.HandleFunc"
                ):
                    break
                calls.add(call)
    return calls


def go_route(call, scope, module, references):
    if text(field(call, "function")) != "http.HandleFunc":
        return
    args = children(field(call, "arguments"))
    if len(args) != 2:
        return
    words = literal(args[0]).split()
    if len(words) == 2:
        handler = ""
        if args[1].type in ("identifier", "selector_expression"):
            handler = references.get(args[1], "") if module else text(args[1])
        return *words, scope, handler


def flag_overlaps(index):
    """Find intersecting templates before filtering to the requested endpoints."""
    trie = {}
    for key in index:
        branch = trie
        for part in key.split("/"):
            branch = branch.setdefault(part, {})
        branch[None] = key

    for key, entries in index.items():
        candidates = [trie]
        for part in key.split("/"):
            candidates = [
                branch[token]
                for branch in candidates
                for token in (branch if part == ":" else (part, ":"))
                if token is not None and token in branch
            ]
        if any(None in branch and branch[None] != key for branch in candidates):
            for entry in entries:
                entry.overlaps = True


def _sources(root, ruby):
    sources = {}
    for file in sorted(root.rglob("*.rb" if ruby else "*.go")):
        rel = file.relative_to(root)
        if any(
            p.startswith(".") or p in ("vendor", "node_modules", "tmp")
            for p in rel.parts
        ):
            continue
        if file.is_symlink() or not file.is_file() or file.name.endswith("_test.go"):
            continue
        sources[rel.as_posix()] = file.read_text(encoding="utf8")
    return sources


class _Definitions:
    """Endpoints share these indexes so later files can supply their handlers."""

    def __init__(self):
        self.functions = defaultdict(lambda: defaultdict(list))
        self.locations = {}
        self.references = {}
        self.class_methods = defaultdict(list)

    def ruby(self, top, file):
        for node in children(top):
            if node.type != "class":
                continue
            owner = text(field(node, "name"))
            for fn in children(field(node, "body")):
                self.locations[fn] = [str(file), fn.start_point.row + 1]
                name = text(field(fn, "name"))
                if (
                    fn.type == "singleton_method"
                    and text(field(fn, "object")) == "self"
                ):
                    self.class_methods[owner + "." + name].append(fn)
                if fn.type == "method":
                    self.functions[owner][name].append(fn)

    def go(self, top, directory, module, targets):
        if module:
            for term in walk(top):
                if term.type not in ("identifier", "selector_expression"):
                    continue
                symbol = field(term, "field") or term
                target = targets.get(str(symbol.start_byte))
                if target:
                    self.references[term] = target
        for node in children(top):
            if node.type == "function_declaration":
                key = text(field(node, "name"))
                if module:
                    key = (Path(module) / directory).as_posix() + "." + key
                self.functions[module or directory][key].append(node)

    def include_class_methods(self):
        for methods in self.functions.values():
            methods.update(self.class_methods)


def _registrations(top, ruby):
    """Retain literal registrations even when their activation is uncertain."""
    if not ruby:
        startup = startup_calls(top)
        for node in walk(top):
            if node.type == "call_expression":
                yield node, node in startup
        return
    for node in walk(top):
        if node.type != "call":
            continue
        parent = node.parent
        if parent.type == "program":
            yield node, False
        elif parent.type == "body_statement":
            draw = parent.parent.parent
            if text(field(draw, "method")) == "draw":
                active = (
                    draw.parent == top
                    and text(field(draw, "receiver")) == "Rails.application.routes"
                    and text(field(draw, "operator")) == "."
                )
                yield node, active


def discover(root, language=None):
    root = Path(root).resolve(strict=True)
    if not language:
        language = "ruby" if (root / "config/routes.rb").is_file() else "go"
    require(language in ("ruby", "go"), "unknown adapter")
    ruby = language == "ruby"
    parser = Parser(Language((tree_sitter_ruby if ruby else tree_sitter_go).language()))
    sources = _sources(root, ruby)
    module, links = ("", {}) if ruby else resolve(root, sources)
    definitions = _Definitions()
    index = defaultdict(list)
    for relative, source in sources.items():
        rel = Path(relative)
        top = parser.parse(source.encode()).root_node
        require(not top.has_error, "source syntax error")
        if ruby:
            definitions.ruby(top, root / rel)
            if relative != "config/routes.rb":
                continue
        else:
            definitions.go(top, rel.parent, module, links.get(relative, {}))
        for node, active in _registrations(top, ruby):
            try:
                item = (
                    ruby_route(node)
                    if ruby
                    else go_route(
                        node, module or rel.parent, module, definitions.references
                    )
                )
                if not item:
                    continue
                method, path, owner, action = item
                key, names = route_key(method, path, language)
            except Unsupported:
                # Dynamic route registrations are outside literal discovery.
                continue
            index[key].append(
                Endpoint(
                    method + " " + path,
                    language,
                    names,
                    definitions.functions[owner],
                    action,
                    definitions.references,
                    definitions.locations,
                    active=active,
                )
            )
    if ruby:
        definitions.include_class_methods()
    flag_overlaps(index)
    return dict(index)
