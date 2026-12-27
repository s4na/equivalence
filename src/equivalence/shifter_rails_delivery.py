"""Follow native Ruby registrations on private snapshots without running Ruby."""

import re
from pathlib import Path

from .model import Unsupported, require
from .shifter_rails_runtime import _args, _calls, _local, _method, inspect_runtime
from .syntax import children, field, function_body, literal, only, text, walk

_INVALID = (Unsupported, OSError, ValueError, LookupError, RecursionError)


def _templates(methods, body):
    # A validated template value is a data dependency of a wrapper. Trace
    # its startup aliases without treating arbitrary locals as handlers.
    aliases = set()
    for node in body:
        if node.type != "assignment":
            continue
        left, right = field(node, "left"), field(node, "right")
        if _local(right) == "load_text_templates":
            aliases.add(text(children(left)[0]))
        elif text(right) in aliases:
            aliases.add(text(left))
        else:
            aliases.discard(text(left))
    names = set()
    if aliases:
        parts = children(only(function_body(methods["load_text_templates"])))
        table = only(_args(parts[0]))
        require(
            _method(parts[0]) == "new"
            and text(field(parts[0], "receiver")) == "TextTemplate"
            and table.type == "hash"
            and _calls(methods["execute_text_template"], "", "call"),
            "incomplete template runtime",
        )
        for entry in children(table):
            name = literal(field(entry, "key"))
            require(
                name not in names and children(field(entry, "value")),
                "missing template body",
            )
            names.add(name)
    for n in walk(methods["initialize_types"]):
        if _local(n) == "call" and literal(_args(n)[1]) == "ExecuteTemplate":
            require(literal(_args(n)[3]) in names, "missing template")
    return aliases


def _definitions(initializer):
    result = {}
    for node in function_body(initializer):
        if node.type == "assignment":
            continue
        require(_local(node) == "register", "unknown initialization")
        owner, name, fn = _args(node)
        key = literal(owner), literal(name)
        require(key not in result and fn.type == "lambda", "ambiguous handler")
        result[key] = fn
    return result


def _body(fn, arity):
    params = children(field(fn, "parameters"))
    require(
        fn.type == "lambda"
        and len(params) == arity
        and all(p.type == "identifier" for p in params),
        "invalid callback",
    )
    return children(field(field(fn, "body"), "body"))


def _pattern(node, depth=0):
    require(depth < 16, "nested expression")
    if node.type == "parenthesized_statements":
        return _pattern(only(children(node)), depth + 1)
    if node.type == "binary" and text(field(node, "operator")) == "+":
        left, right = children(node)
        return _pattern(left, depth + 1) + _pattern(right, depth + 1)
    if _local(node) == "package_value":
        pkg, method = map(literal, _args(node))
        require(pkg == "http" and method.startswith("Method"), "unknown HTTP method")
        return method[6:].upper()
    return literal(node)


def _key(node):
    method, path = re.split(r"[ \t]+", _pattern(node), maxsplit=1)
    require(path != "/", "root prefix")
    if path == "/{$}":
        return method, "/"
    path = re.sub(r"\{(\w+)(\.\.\.)?\}", lambda m: ("*" if m[2] else ":") + m[1], path)
    return method, path


def _helper(node):
    args = _args(node)
    if _local(node) == "typed_call":
        return (literal(args[0]), literal(args[2])), [args[1], *args[3:]]
    require(_local(node) == "invoke" and literal(args[0]) == "", "unknown helper")
    return ("", literal(args[1])), args[2:]


def _invokes(node, package, name, arity):
    args = _args(node)
    return (
        _local(node) == "invoke"
        and len(args) == arity + 2
        and tuple(map(literal, args[:2])) == (package, name)
    )


def _registrations(factory, functions):
    seen, calls = set(), {}

    def visit(key, arity, depth):
        require(depth < 64 and key not in seen, "ambiguous setup")
        seen.add(key)
        body = _body(functions[key], arity)
        if body and body[-1].type == "nil":
            body.pop()
        if depth == 0:
            end = body.pop()
            if key == ("", "main"):
                if _invokes(end, "log", "Fatal", 1):
                    end = _args(end)[2]
                require(
                    _invokes(end, "http", "ListenAndServe", 2), "missing HTTP listener"
                )
                if body and _invokes(body[0], "slog", "SetDefault", 1):
                    body.pop(0)
            else:
                require(
                    end.type == "return"
                    and only(children(only(children(end)))).type != "nil",
                    "missing mux return",
                )
        for node in body:
            if node.type == "assignment":
                continue
            args = _args(node)
            if _local(node) == "call" or (
                _local(node) == "invoke" and literal(args[0]) == "http"
            ):
                require(
                    len(args) == 4 and literal(args[1]) in {"Handle", "HandleFunc"},
                    "unknown mux call",
                )
                route = _key(args[2])
                require(route not in calls, "duplicate registration")
                calls[route] = args[3]
            else:
                name, params = _helper(node)
                visit(name, len(params), depth + 1)

    visit(factory, int(bool(factory[0])), 0)
    return calls


def _check_response(fn, arity, captured=(), templates=()):
    # Require a recognizable response operation. A nil-only lambda can otherwise
    # become an accidental HTTP 200. Do not count unused nested closures.
    pending = []
    for item in _body(fn, arity):
        pending.append(item)
        if item.type == "return":
            break
    responds = False
    while pending:
        node = pending.pop()
        if node.type == "lambda":
            continue
        method = _local(node)
        if _method(node) == "call" and text(field(node, "receiver")) in captured:
            responds |= len(_args(node)) == 2
        if method in {"call", "invoke"}:
            args = _args(node)
            name = literal(args[1])
            if method == "call":
                if name == "ExecuteTemplate":
                    require(
                        text(args[0]) in templates and len(args) == 5,
                        "unbound template",
                    )
                responds |= (
                    name
                    in {
                        "WriteHeader",
                        "Write",
                        "Encode",
                        "ExecuteTemplate",
                        "ServeHTTP",
                    }
                    and len(args) >= 3
                )
            else:
                responds |= (literal(args[0]), name) in {
                    ("http", "Error"),
                    ("http", "NotFound"),
                    ("fmt", "Fprint"),
                    ("fmt", "Fprintln"),
                    ("fmt", "Fprintf"),
                    ("io", "WriteString"),
                } and len(args) >= 3
        pending.extend(children(node))
    require(responds, "missing response")


def _cast(node):
    if _local(node) == "cast":
        kind, handler = _args(node)
        require(literal(kind) == "http.HandlerFunc", "unsupported handler cast")
        return handler
    return None


def _target(node, functions, checked, aliases, depth=0):
    require(depth < 32, "nested handlers")
    if node.type == "identifier" and text(node) in aliases and depth:
        return "?"
    if node.type == "lambda":
        _check_response(node, 2, templates=aliases)
        return "func@"
    cast = _cast(node)
    if cast is not None:
        return (
            ".HandlerFunc("
            + _target(cast, functions, checked, aliases, depth + 1)
            + ")"
        )
    method = _local(node)
    if method in {"global", "method_value"}:
        args = _args(node)
        if method == "global":
            key = "", literal(only(args))
        else:
            owner, _, name = args
            key = literal(owner), literal(name)
        if key not in checked:
            _check_response(functions[key], 2 + int(bool(key[0])))
            checked.add(key)
        return ("." if key[0] else "") + key[1]
    key, args = _helper(node)
    params = args[1:] if key[0] else args
    template_args = tuple(
        i
        for i, arg in enumerate(args)
        if arg.type == "identifier" and text(arg) in aliases
    )
    signature = (key, len(args), template_args)
    if signature not in checked:
        body = _body(functions[key], len(args))
        ret = only([n for n in body if n.type == "return"])
        value = only(children(only(children(ret))))
        captured = [text(p) for p in children(field(functions[key], "parameters"))]
        templates = {captured[i] for i in template_args}
        _check_response(_cast(value) or value, 2, set(captured) - templates, templates)
        checked.add(signature)
    nested = [_target(arg, functions, checked, aliases, depth + 1) for arg in params]
    return ("." if key[0] else "") + key[1] + "(" + ", ".join(nested) + ")"


def _normalize(target):
    # The compiler renames the receiver and drops function source coordinates.
    shape = re.sub(r"func@[^(),]+:\d+:\d+", "func@", target)
    return re.sub(r"\b\w+\.", ".", shape)


def missing_rails_handlers(app: Path, routes: list[dict]) -> list[int]:
    """Return one-based gaps. This checks generated links, not dispatch semantics."""
    try:
        factory, expected, bindings, methods = inspect_runtime(app)
        functions = _definitions(methods["initialize_types"])
        aliases = _templates(methods, _body(functions[factory], int(bool(factory[0]))))
        calls = _registrations(factory, functions)
        require(
            list(calls) == expected and len(routes) == len(expected),
            "inconsistent mux registrations",
        )
    except _INVALID:
        return list(range(1, len(routes) + 1))
    missing, checked = [], set()
    for i, route in enumerate(routes, 1):
        try:
            key = route["method"], route["path"]
            shape = _target(calls[key], functions, checked, aliases)
            if (
                key == expected[i - 1]
                and bindings[key] == route["target"]
                and (
                    shape == _normalize(route["target"])
                    or (
                        "?" in shape
                        and re.fullmatch(
                            re.escape(shape).replace(r"\?", r"\w+"),
                            _normalize(route["target"]),
                        )
                    )
                )
            ):
                continue
        except _INVALID:
            pass
        missing.append(i)
    return missing
