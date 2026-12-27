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
_RESOURCE_OPTIONS = _OPTIONS | {"only", "except", "module", "param", "path"}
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


def _registration(call):
    return call.type == "call_expression" and text(
        field(field(call, "function"), "field")
    ) in ("HandleFunc", "Handle")


def _registration_args(call):
    receiver = field(field(call, "function"), "operand")
    args = children(field(call, "arguments"))
    while receiver is not None and receiver.type == "selector_expression":
        receiver = field(receiver, "operand")
    require(
        receiver is not None and receiver.type == "identifier" and len(args) == 2,
        "unsupported registration",
    )
    return args


def _string_expr(node, values, depth=0):
    require(depth <= 16, "nested route expression")
    if node.type == "identifier":
        name = text(node)
        require(name in values, "unknown pattern name")
        return values[name]
    if node.type == "binary_expression":
        require(text(field(node, "operator")) == "+", "unsupported pattern operator")
        left = _string_expr(field(node, "left"), values, depth + 1)
        right = _string_expr(field(node, "right"), values, depth + 1)
        require(len(left) + len(right) <= 8192, "oversized pattern")
        return left + right
    return text(node)[1:-1] if node.type == "raw_string_literal" else literal(node)


def _range_values(call):
    """Expand a direct loop over a small literal slice, with one optional prefix."""
    statement = call.parent
    require(statement.type == "expression_statement", "indirect registration")
    block = statement.parent.parent
    require(
        block.type == "block" and block.parent.type == "for_statement", "expected range"
    )
    clause = children(block.parent)[0]
    names = children(field(clause, "left"))
    source = field(clause, "right")
    require(
        clause.type == "range_clause"
        and any(c.type == ":=" for c in clause.children)
        and len(names) == 2
        and text(names[0]) == "_"
        and text(names[1]) != "_"
        and source.type == "composite_literal"
        and text(field(source, "type")) == "[]string",
        "expected a literal string range",
    )
    items = children(field(source, "body"))
    require(
        1 <= len(items) <= 32 and all(n.type == "literal_element" for n in items),
        "unsupported slice elements",
    )
    variable = text(names[1])
    prefix = expr = None
    # Check the entire body. A break or return after this registration
    # can still prevent the next literal from reaching it.
    require(statement.parent.named_child_count <= 64, "registration block too large")
    body = children(statement.parent)
    if body[0].type == "short_var_declaration":
        declaration = body.pop(0)
        lhs, rhs = (children(field(declaration, side)) for side in ("left", "right"))
        require(
            len(lhs) == len(rhs) == 1 and text(lhs[0]) not in ("_", variable),
            "ambiguous prefix",
        )
        prefix, expr = text(lhs[0]), rhs[0]
    for stmt in body:
        require(stmt.type == "expression_statement", "unknown loop effects")
        op = children(stmt)[0]
        require(_registration(op), "unknown loop call")
        pattern, handler = _registration_args(op)
        require(
            all(
                text(n) not in (variable, prefix)
                for n in walk(handler)
                if n.type == "identifier"
            ),
            "loop variable may escape",
        )
        if op != call:
            # Other pattern expressions can change the binding.
            _string_expr(pattern, {variable: "", prefix: ""})
    for item in items:
        values = {variable: _string_expr(children(item)[0], {})}
        if expr is not None:
            values[prefix] = _string_expr(expr, values)
        yield values


def route_pattern(method, path, language=None):
    """Keep prefix and tail captures distinct from whole-segment slots."""
    parts = path.split("/")
    marks = {}
    for i, part in enumerate(parts[1:], 1):
        if language != "go" and (
            match := re.fullmatch(r"([\w~@!+,=-]+):([a-zA-Z_]\w*)", part)
        ):
            parts[i] = ":" + match[2]
            marks[i] = match[1] + ":"
        elif i == len(parts) - 1 and (
            match := re.fullmatch(r"\*([a-zA-Z_]\w*)|\{([a-zA-Z_]\w*)\.\.\.\}", part)
        ):
            require(
                language != "go" if match[1] else language != "ruby",
                "unsupported tail capture",
            )
            parts[i] = ":" + match[1] if match[1] else "{" + match[2] + "}"
            marks[i] = "*"
        elif re.fullmatch(r"[\w.~@!+,=-]+", part) and part not in (".", ".."):
            # A concrete request can also contain a literal prefix.
            parts[i] = "literal"
            marks[i] = part
    # Reuse the ordinary segment and duplicate-name checks without widening
    # the path syntax accepted by the symbolic endpoint comparison.
    key, params = route_key(method, "/".join(parts), language)
    normalized = key.split("/")
    for i, mark in marks.items():
        normalized[i] = mark
    return "/".join(normalized), params


def _go_key(pattern):
    match = re.fullmatch(r"([A-Z]+)[ \t]+(/\S*)", pattern)
    require(match, "expected literal method and path")
    # The literal ServeMux pattern "/" matches an entire subtree. Only
    # "/{$}" asserts an exact root match.
    require(match[2] != "/", "unbounded root prefix")
    path = "/" if match[2] == "/{$}" else match[2]
    return route_pattern(match[1], path, "go")[0]


def _go(call):
    pattern = _registration_args(call)[0]
    if any(n.type == "identifier" for n in walk(pattern)):
        return [
            _go_key(_string_expr(pattern, values)) for values in _range_values(call)
        ]
    return [_go_key(_string_expr(pattern, {}))]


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
    path_scope = False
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
        if kind in ("collection", "member", "nested"):
            require(not args and on is None, "ambiguous resource scope")
            on = kind
            continue
        require(args, "unsupported route context")
        if kind in ("resource", "resources"):
            require(not path_scope or on == "nested", "ambiguous path scope")
            require(
                _options(args[1:], _RESOURCE_OPTIONS), "unsupported resource context"
            )
            yield kind, args, on
            on = None
            path_scope = False
            continue
        if kind == "namespace":
            require(
                _options(args[1:], _OPTIONS | {"module", "path"}),
                "unsupported namespace",
            )
        else:
            require(
                kind == "scope"
                and _options(_scope_args(args)[1], _OPTIONS | {"module", "path"}),
                "unsupported scope",
            )
            if _scope_path(args):
                require(on is None, "ambiguous path scope")
                path_scope = True
        yield kind, args, None
    raise Unsupported("outside a route block")


def _scope_args(args):
    """Rails joins leading positional paths and keeps options separate."""
    first = next((i for i, arg in enumerate(args) if arg.type == "pair"), len(args))
    return args[:first], args[first:]


def _scope_path(args, *, allow_empty=False):
    positional, options = _scope_args(args)
    nodes = [
        field(a, "value")
        for a in options
        if text(field(a, "key")).removeprefix(":") == "path"
    ]
    if positional:
        require(not nodes, "conflicting scope paths")
        parts = [
            _symbol(arg) if arg.type == "simple_symbol" else literal(arg).strip("/")
            for arg in positional
        ]
        path = "/" + "/".join(parts)
    elif nodes:
        require(len(nodes) == 1, "ambiguous scope path")
        path = "/" + literal(nodes[0]).strip("/")
    else:
        return ""
    if path == "/" and allow_empty:
        return ""
    _, slots = route_key("GET", path, "ruby")
    require(
        path != "/"
        and not any(
            re.fullmatch(r"id|controller|action|format|parent_\d+", n) for n in slots
        ),
        "ambiguous scope parameter",
    )
    return path


def _named_path(args):
    """Only the URL changes. Keep the declared name for the controller and keys."""
    first = args[0]
    name = _symbol(first) if first.type == "simple_symbol" else literal(first)
    require(re.fullmatch(r"[a-zA-Z_]\w*", name), "unsupported resource name")
    paths = [
        field(arg, "value")
        for arg in args[1:]
        if text(field(arg, "key")).removeprefix(":") == "path"
    ]
    if not paths:
        return "/" + name
    require(len(paths) == 1 and paths[0] is not None, "ambiguous path override")
    return _scope_path(paths, allow_empty=True)


def _resources(prefix, args, plural):
    require(
        _options(args[1:], _RESOURCE_OPTIONS),
        "unsupported resources",
    )
    path = prefix + _named_path(args)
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
        (method, url or "/", action)
        for action in actions
        for method, url in routes[action]
    ]


def _match_verbs(args):
    """Expand a static via option as a unit, never a guessed subset."""
    require(all(arg.type == "pair" for arg in args[1:]), "dynamic match options")
    values = [
        field(arg, "value")
        for arg in args[1:]
        if text(field(arg, "key")).removeprefix(":") == "via"
    ]
    require(len(values) == 1 and values[0] is not None, "missing or ambiguous via")
    value = values[0]
    if value.type in ("array", "symbol_array", "string_array"):
        values = children(value)
    require(0 < len(values) <= len(_VERBS), "unsupported verb count")
    methods = []
    for node in values:
        if node.type in ("bare_symbol", "bare_string"):
            method = text(node)
        elif node.type == "simple_symbol":
            method = _symbol(node)
        else:
            method = literal(node)
        require(method.isascii() and method.lower() in _VERBS, "unsupported verb")
        require(method.upper() not in methods, "duplicate verb")
        methods.append(method.upper())
    return methods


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
    if verb == "root" and scopes and scopes[0][0] == "resources" and not scopes[0][2]:
        scopes[0] = ("resources", scopes[0][1], "collection")
    scopes.reverse()
    prefix = ""
    for i, (kind, parent_args, member) in enumerate(scopes):
        if kind == "scope":
            prefix += _scope_path(parent_args)
        else:
            prefix += _named_path(parent_args)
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

    allowed = _OPTIONS | {"to", "action", "on"}
    if verb == "match":
        allowed.add("via")
        methods = _match_verbs(args)
        require(
            args[0].type == "pair"
            or any(
                text(field(opt, "key")).removeprefix(":") in ("to", "controller")
                for opt in args[1:]
            )
            or any(kind in ("resource", "resources") for kind, _, _ in scopes),
            "missing match target",
        )
    else:
        require(verb in _VERBS, "unsupported route verb")
        methods = [verb.upper()]
    require(_options(args[1:], allowed), "unsupported route options")
    node = field(args[0], "key") if args[0].type == "pair" else args[0]
    require(node is not None, "missing path")
    path = _symbol(node) if node.type == "simple_symbol" else literal(node)
    url = (prefix + "/" + path.strip("/")).rstrip("/") or "/"
    return scopes, [(method, url, None) for method in methods]


def _ruby(call, wrappers=()):
    _, routes = ruby_declaration(call, wrappers)
    return [route_pattern(method, path, "ruby")[0] for method, path, _ in routes]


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
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            errors += 1
            continue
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
            elif not _registration(node):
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
            | {"scope", "namespace", "collection", "member", "nested", "draw"}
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
