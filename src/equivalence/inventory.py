"""List literal route candidates for review without resolving or loading handlers."""

import os
import re
from pathlib import Path

import tree_sitter_go
import tree_sitter_ruby
from tree_sitter import Language, Parser

from .discovery import children, field, literal, route_key, text, walk
from .model import Unsupported, require

_VERBS = {"get", "post", "put", "patch", "delete", "options", "head"}
_DECLARATIONS = _VERBS | {"resources", "resource", "match", "mount", "root"}
_SKIP = {"vendor", "test", "tests", "testdata", "node_modules", "tmp"}
_OPTIONS = {"as", "constraints", "defaults", "format", "controller"}
_RESOURCE_OPTIONS = _OPTIONS | {"only", "except", "module", "param"}
_FILE_LIMIT = 4 * 1024 * 1024


def _go_files(root):
    def unreadable(_):
        raise Unsupported("cannot enumerate source directory")

    for current, dirs, files in os.walk(root, onerror=unreadable):
        directory = Path(current)
        dirs[:] = [
            name
            for name in dirs
            if name not in _SKIP
            and not name.startswith(".")
            and not (directory / name).is_symlink()
        ]
        for name in files:
            if (
                name.startswith(".")
                or not name.endswith(".go")
                or name.endswith("_test.go")
            ):
                continue
            path = directory / name
            if not path.is_symlink() and path.is_file():
                yield path


def _go(call):
    receiver = field(field(call, "function"), "operand")
    args = children(field(call, "arguments"))
    require(
        receiver.type == "identifier" and len(args) == 2, "unsupported registration"
    )
    pattern = (
        text(args[0])[1:-1]
        if args[0].type == "raw_string_literal"
        else literal(args[0])
    )
    match = re.fullmatch(r"([A-Z]+)[ \t]+(/\S*)", pattern)
    require(match, "expected literal method and path")
    # The literal ServeMux pattern "/" matches an entire subtree. Only
    # "/{$}" asserts an exact root match.
    require(match[2] != "/", "unbounded root prefix")
    path = "/" if match[2] == "/{$}" else match[2]
    return [route_key(match[1], path, "go")[0]]


def _symbol(node):
    require(
        node.type == "simple_symbol" and re.fullmatch(r":[a-zA-Z_]\w*", text(node)),
        "expected simple symbol",
    )
    return text(node)[1:]


def _options(args, allowed):
    return all(
        arg.type == "pair"
        and field(arg, "key").type in ("simple_symbol", "hash_key_symbol")
        and text(field(arg, "key")).removeprefix(":") in allowed
        for arg in args
    )


def _scopes(call, wrappers, on=None):
    # Resolve nearest parent first. A collection excludes the parent id
    # only at that level. Singular resources never introduce one.
    for _ in range(32):
        if call.parent.type not in ("body_statement", "block_body"):
            break
        call = call.parent.parent.parent
        require(call.type == "call", "unsupported block")
        kind = text(field(call, "method"))
        if kind == "draw":
            require(
                call.parent.type == "program"
                and text(field(call, "receiver")) == "Rails.application.routes"
                and text(field(call, "operator")) == "."
                and on is None,
                "unsupported route owner",
            )
            return
        args = children(field(call, "arguments"))
        require(not field(call, "receiver"), "unsupported route context")
        if kind in wrappers:
            continue
        if kind in ("collection", "member"):
            require(not args and on is None, "ambiguous resource scope")
            on = kind
            continue
        require(args, "unsupported route context")
        if kind in ("resource", "resources"):
            require(
                _options(args[1:], _RESOURCE_OPTIONS), "unsupported resource context"
            )
            yield kind, args, on
            on = None
            continue
        if kind == "namespace":
            require(_options(args[1:], _OPTIONS | {"module"}), "unsupported namespace")
        else:
            require(
                kind == "scope" and _options(args, _OPTIONS | {"module"}),
                "unsupported scope",
            )
        yield kind, args, None
    raise Unsupported("outside a route block")


def _resources(prefix, args, plural):
    require(
        _options(args[1:], _RESOURCE_OPTIONS),
        "unsupported resources",
    )
    path = prefix + "/" + _symbol(args[0])
    item = path + "/:id" if plural else path
    routes = {
        "show": [("GET", item)],
        "create": [("POST", path)],
        "update": [("PATCH", item), ("PUT", item)],
        "destroy": [("DELETE", item)],
        "new": [("GET", path + "/new")],
        "edit": [("GET", item + "/edit")],
    }
    if plural:
        routes["index"] = [("GET", path)]
    actions = set(routes)
    filters = [
        (text(field(arg, "key")).removeprefix(":"), field(arg, "value"))
        for arg in args[1:]
    ]
    filters = [(key, value) for key, value in filters if key in ("only", "except")]
    require(len(filters) <= 1, "ambiguous resource filters")
    if filters:
        key, value = filters[0]
        require(value is not None, "missing actions")
        nodes = children(value) if value.type in ("array", "symbol_array") else [value]
        selected = {
            text(n).removeprefix(":")
            for n in nodes
            if n.type in ("simple_symbol", "bare_symbol")
        }
        require(
            len(selected) == len(nodes) and selected <= actions, "unsupported actions"
        )
        actions = selected if key == "only" else actions - selected
    return [
        (method, url, action) for action in actions for method, url in routes[action]
    ]


def ruby_declaration(call, wrappers=()):
    """Retain enclosing scopes and actions until inventory normalizes the path."""
    verb = text(field(call, "method"))
    args = children(field(call, "arguments"))
    require(args and not field(call, "receiver"), "unsupported declaration")
    on = None
    for option in args[1:]:
        if text(field(option, "key")).removeprefix(":") == "on":
            value = field(option, "value")
            require(on is None and value is not None, "ambiguous resource scope")
            on = _symbol(value)
            require(on in ("member", "collection"), "unsupported resource scope")
    scopes = list(_scopes(call, wrappers, on))
    scopes.reverse()
    prefix = ""
    for i, (kind, parent_args, member) in enumerate(scopes):
        if kind != "scope":
            prefix += "/" + _symbol(parent_args[0])
        if kind == "resources" and member != "collection":
            prefix += f"/:parent_{i}"
    if verb in ("resource", "resources"):
        return scopes, _resources(prefix, args, verb == "resources")
    require(not field(call, "block"), "unsupported route block")
    if verb == "root":
        options = args[1:] if args[0].type == "string" else args
        require(
            _options(options, _OPTIONS | {"to", "action"}), "unsupported root options"
        )
        return scopes, [("GET", prefix or "/", None)]

    require(
        verb in _VERBS and _options(args[1:], _OPTIONS | {"to", "action", "on"}),
        "unsupported route options",
    )
    node = field(args[0], "key") if args[0].type == "pair" else args[0]
    require(node is not None, "missing path")
    path = _symbol(node) if node.type == "simple_symbol" else literal(node)
    if not path.startswith("/"):
        path = "/" + path
    return scopes, [(verb.upper(), prefix + path, None)]


def _ruby(call, wrappers=()):
    _, routes = ruby_declaration(call, wrappers)
    return [route_key(method, path, "ruby")[0] for method, path, _ in routes]


def _scan(root, wrappers=()):
    root = Path(root)
    require(not root.is_symlink() and root.is_dir(), "expected a source directory")
    routes = root / "config/routes.rb"
    ruby = (
        not routes.parent.is_symlink() and not routes.is_symlink() and routes.is_file()
    )
    parser = Parser(Language((tree_sitter_ruby if ruby else tree_sitter_go).language()))
    files = [routes] if ruby else _go_files(root)
    keys = set()
    scanned = unsupported = duplicates = errors = total = count = 0
    for path in files:
        count += 1
        require(count <= 10_000, "too many source files")
        with path.open("rb") as stream:
            data = stream.read(_FILE_LIMIT + 1)
        total += len(data)
        require(
            len(data) <= _FILE_LIMIT and total <= 128 * 1024 * 1024,
            "source size limit exceeded",
        )
        top = parser.parse(data).root_node
        if top.has_error:
            errors += 1
            continue
        for node in walk(top):
            if ruby:
                if (
                    node.type != "call"
                    or text(field(node, "method")) not in _DECLARATIONS
                ):
                    continue
            elif node.type != "call_expression" or text(
                field(field(node, "function"), "field")
            ) not in ("HandleFunc", "Handle"):
                continue
            scanned += 1
            try:
                for key in _ruby(node, wrappers) if ruby else _go(node):
                    duplicates += key in keys
                    keys.add(key)
            except Unsupported:
                unsupported += 1
    return keys, {
        "language": "ruby" if ruby else "go",
        "files": count,
        "scanned": scanned,
        "unsupported": unsupported,
        "syntax_errors": errors,
        "duplicates": duplicates,
    }


def validate_wrappers(wrappers):
    require(
        isinstance(wrappers, (list, tuple, set, frozenset))
        and all(
            isinstance(name, str)
            and re.fullmatch(r"[a-z_]\w*", name)
            and name
            not in _DECLARATIONS
            | {"scope", "namespace", "collection", "member", "draw"}
            for name in wrappers
        ),
        "expected path-neutral custom block names",
    )


def inventory(left, right, *, wrappers=()):
    """Compare sets of normalized syntax candidates. Registrations can be inactive."""
    validate_wrappers(wrappers)
    a, left_counts = _scan(left, wrappers)
    b, right_counts = _scan(right, wrappers)
    return {
        "assumed_transparent": sorted(set(wrappers)),
        "shared": sorted(a & b),
        "left_only": sorted(a - b),
        "right_only": sorted(b - a),
        "left": left_counts,
        "right": right_counts,
    }
