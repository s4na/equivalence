"""Check the Rails router and runtime used by generated Go handlers."""

import tree_sitter_ruby
from tree_sitter import Language, Parser

from .model import Unsupported, require
from .syntax import children, field, function_body, literal, only, text, walk

_LIMIT = 4 * 1024 * 1024
_CORE = {
    "actions.rb": {"initialize_types"},
    "rack.rb": {"serve", "build_mux", "bind_route"},
    "dispatch.rb": {
        "initialize",
        "register",
        "global",
        "call",
        "typed_call",
        "method_value",
    },
    "functions.rb": {"builtin", "invoke"},
    "http.rb": {"http_function", "web_call", "write_status", "write_body"},
}


def _read(app, name):
    path = app / name
    require(
        not path.parent.is_symlink() and not path.is_symlink() and path.is_file(),
        "missing Ruby file",
    )
    with path.open("rb") as stream:
        source = stream.read(_LIMIT + 1)
    require(len(source) <= _LIMIT, "oversized Ruby file")
    source.decode("utf8")
    root = Parser(Language(tree_sitter_ruby.language())).parse(source).root_node
    require(not root.has_error, "invalid Ruby file")
    return children(root)


def _method(node):
    if node is not None and node.type == "call":
        return text(field(node, "method"))
    return ""


def _args(node):
    return children(field(node, "arguments"))


def _local(node):
    return _method(node) if field(node, "receiver") is None else ""


def _calls(node, receiver, method):
    return any(
        _method(n) == method and text(field(n, "receiver")) == receiver
        for n in walk(node)
    )


def _loads(nodes):
    return {literal(only(_args(n))) for n in nodes if _local(n) == "require_relative"}


def _members(nodes):
    for node in nodes:
        if _local(node) == "require":
            continue
        require(
            node.type == "class" and text(field(node, "name")) == "ShiftedProgram",
            "unexpected Ruby class",
        )
        yield from children(field(node, "body"))


def _pair(node):
    require(
        node.type == "array" and len(children(node)) == 2, "expected a literal pair"
    )
    return tuple(map(literal, children(node)))


def _program(app):
    nodes = _read(app, "lib/program.rb")
    require(
        nodes
        and _CORE.keys() <= _loads(nodes[:-1])
        and all(_local(n) == "require_relative" for n in nodes[:-1]),
        "missing program dependencies",
    )
    constants = {}
    for node in _members(nodes[-1:]):
        name, value = text(field(node, "left")), field(node, "right")
        array = field(value, "receiver")
        require(
            node.type == "assignment"
            and name not in constants
            and _method(value) == "freeze"
            and array is not None
            and array.type == "array",
            "invalid dispatch constants",
        )
        constants[name] = array
    return _pair(constants["FACTORY"]), list(
        map(_pair, children(constants["REGISTRATIONS"]))
    )


def _runtime(app, factory):
    boot = _read(app, "config/application.rb")
    require("../lib/program" in _loads(boot), "program not loaded")
    resolver = only(
        [
            item
            for node in boot
            for item in walk(node)
            if item.type == "assignment"
            and text(field(item, "left")) == "config.x.shifted_resolver"
        ]
    )
    require(_calls(resolver, "ShiftedProgram.new", "serve"), "missing Rack resolver")
    methods = {}
    for name, required in _CORE.items():
        defined = set()
        for node in _members(_read(app, f"lib/{name}")):
            if node.type == "method":
                key = text(field(node, "name"))
                require(key not in methods, "ambiguous method")
                methods[key] = node
                defined.add(key)
        require(required <= defined, "missing runtime method")
    serve, build = methods["serve"], methods["build_mux"]
    require(
        any(text(n) == "initialize_types" for n in function_body(methods["initialize"]))
        and _stores(methods["register"], "@methods")
        and _stores(methods["bind_route"], "mux")
        and any(text(field(n, "right")) == "FACTORY" for n in function_body(build))
        and _calls(build, "", "typed_call" if factory[0] else "invoke")
        and any(text(field(n, "right")) == "build_mux" for n in function_body(serve))
        and _calls(serve, "mux", "fetch")
        and any(
            _method(node) == "call"
            and text(field(node, "receiver")) == "fn"
            and len(_args(node)) == 2
            and text(_args(node)[0]) == "res"
            for node in function_body(serve)
        )
        and _calls(serve, "res", "status")
        and _calls(serve, "res.body", "string"),
        "missing action dispatch",
    )
    _check_dispatch(methods)
    _check_http(methods)
    return methods


def _stores(method, obj):
    value = text(children(field(method, "parameters"))[-1])
    return any(
        node.type == "assignment"
        and text(field(field(node, "left"), "object")) == obj
        and text(field(node, "right")) == value
        for node in function_body(method)
    )


def _branch(method, label):
    # Follow the selected case arm. The other ServeMux registration branch
    # cannot substitute for an omitted instance or package-level operation.
    return only(
        [
            node
            for node in walk(method)
            if node.type == "when"
            and any(
                label == (literal(part) if part.type == "string" else text(part))
                for child in children(node)
                if child.type == "pattern"
                for part in children(child)
            )
        ]
    )


def _check_dispatch(methods):
    invoke = methods["invoke"]
    require(
        _calls(_branch(invoke, ""), "", "builtin")
        and _calls(_branch(invoke, "http"), "", "http_function")
        and _calls(methods["builtin"], "", "global")
        and _calls(methods["global"], "@methods", "fetch")
        and _calls(methods["method_value"], "", "typed_call")
        and _calls(methods["typed_call"], "@methods", "fetch")
        and _calls(_branch(methods["call"], "Mux"), "", "web_call")
        and _calls(_branch(methods["call"], "Response"), "", "web_call"),
        "missing dispatch dependency",
    )


def _check_http(methods):
    web = methods["web_call"]
    package = methods["http_function"]
    response = _branch(web, "Response")
    require(
        _calls(_branch(package, "NewServeMux"), "Mux", "new")
        and _calls(_branch(package, "HandleFunc"), "", "bind_route")
        and _calls(_branch(package, "Handle"), "", "bind_route")
        and _calls(_branch(web, "Mux"), "", "bind_route")
        and _calls(response, "", "write_status")
        and _calls(response, "", "write_body")
        and any(
            text(field(n, "left")) == "res.status" and text(field(n, "right")) == "code"
            for n in function_body(methods["write_status"])
        )
        and _calls(methods["write_body"], "", "write_status")
        and _calls(methods["write_body"], "res.body", "write"),
        "missing HTTP implementation",
    )


def _bindings(app):
    draw = only(_read(app, "config/routes.rb"))
    require(
        _method(draw) == "draw"
        and text(field(draw, "receiver")) == "Rails.application.routes",
        "missing route declarations",
    )
    body = children(field(field(draw, "block"), "body"))
    resolver = only([n for n in body if text(field(n, "left")) == "resolve_route"])
    require(
        text(field(resolver, "right")) == "Rails.application.config.x.shifted_resolver",
        "missing resolver",
    )
    bind = only([n for n in body if text(field(n, "left")) == "bind"])
    require(_calls(bind, "resolve_route", "call"), "missing resolver call")
    result = {}
    for node in body:
        verb = _local(node)
        if verb not in {"get", "post", "put", "patch", "delete", "options", "match"}:
            continue
        path, *pairs = _args(node)
        path = literal(path)
        if verb == "match":
            via = only([p for p in pairs if text(field(p, "key")) == "via"])
            verb = text(field(via, "value")).removeprefix(":")
        entry = only([p for p in pairs if text(field(p, "key")) == "to"])
        value = field(entry, "value")
        require(
            _method(value) == "call"
            and text(field(value, "receiver")) == "bind"
            and len(_args(value)) == 5,
            "unbound route",
        )
        method, pattern, target = map(literal, _args(value)[:3])
        expected = "/(" + pattern[1:] + ")" if pattern.startswith("/*") else pattern
        key = method, pattern
        require(
            key not in result and method == verb.upper() and path == expected,
            "inconsistent route binding",
        )
        result[key] = target
    return result


def inspect_runtime(app):
    """Read each linked component once from a bounded snapshot."""
    factory, expected = _program(app)
    return factory, expected, _bindings(app), _runtime(app, factory)


def _redirect_body(fn):
    # Only direct statements can bind or send a header. A nested lambda or
    # a header set after WriteHeader cannot establish this link.
    params = {text(n) for n in children(field(fn, "parameters"))}
    url = headers = location = sent = False
    for node in function_body(fn):
        if node.type == "return":
            break
        if node.type == "assignment":
            name, value = text(field(node, "left")), field(node, "right")
            if name == "headers":
                headers = text(value) == 'call(res, "Header")'
            elif name == "url":
                url = text(value) == "redirect_url(request, target)"
            elif name == "location":
                location = (
                    url
                    and _method(value) == "gsub"
                    and text(field(value, "receiver")) == "url.b"
                )
            elif name in params:
                return False
        elif _local(node) == "header_call":
            sent = (
                headers
                and location
                and text(node) == 'header_call(headers, "Set", ["Location", location])'
            )
        elif _local(node) == "call":
            return sent and text(node) == 'call(res, "WriteHeader", status)'
    return False


def _rack_headers(serve, write_status):
    # A committed response prefers the snapshot. Observing res.headers
    # somewhere in a fallback does not establish where the values came from.
    dispatch = only(
        [
            index
            for index, node in enumerate(serve)
            if _method(node) == "call" and text(field(node, "receiver")) == "fn"
        ]
    )
    binding = only(
        [
            index
            for index, node in enumerate(serve)
            if text(field(node, "left")) == "headers"
        ]
    )
    result = only(
        [
            index
            for index, n in enumerate(serve)
            if n.type == "array"
            and len(children(n)) == 3
            and text(children(n)[1]) == "headers"
        ]
    )
    if not dispatch < binding < result:
        return False
    source = text(field(serve[binding], "right"))
    if source == "res.headers":
        return True
    if source != (
        "(res.sent || res.headers).transform_keys(&:downcase)"
        ".transform_values { |vs| vs.one? ? vs.first : vs }"
    ):
        return False
    snapshot = only(
        [
            text(field(n, "right"))
            for n in function_body(write_status)
            if text(field(n, "left")) == "res.sent"
        ]
    )
    return snapshot == "res.headers.transform_values(&:dup)"


def supports_redirect(methods):
    """Check the optional package call once. Other handlers do not depend on it."""
    try:
        for method, arguments in (
            ("http_function", ["name", "args"]),
            ("redirect", ["res", "request", "target", "status"]),
            ("redirect_url", ["request", "target"]),
            ("header_call", ["headers", "name", "args"]),
        ):
            params = children(field(methods[method], "parameters"))
            if list(map(text, params)) != arguments:
                return False
        branch = _branch(methods["http_function"], "Redirect")
        setter = _branch(methods["header_call"], "Set")
        response = _branch(methods["web_call"], "Response")
        serve = function_body(methods["serve"])
        return (
            text(only(children(field(branch, "body")))) == "redirect(*args)"
            and _redirect_body(methods["redirect"])
            and any(
                text(n) == "target"
                for n in walk(field(methods["redirect_url"], "body"))
            )
            and _calls(response, "obj", "headers")
            and any(
                node.type == "binary"
                and text(field(node, "operator")) == "<<"
                and text(field(node, "right")) == "value"
                and any(
                    text(field(n, "object")) == "headers"
                    for n in walk(field(node, "left"))
                )
                for node in children(field(setter, "body"))
            )
            and _rack_headers(serve, methods["write_status"])
        )
    except (Unsupported, KeyError):
        return False
