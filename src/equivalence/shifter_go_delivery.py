"""Follow generated Go registrations without running the server or the input."""

import re
from pathlib import Path

import tree_sitter_go
from tree_sitter import Language, Parser

from .model import Unsupported, require
from .syntax import (
    children,
    field,
    function_body,
    literal,
    only,
    statements,
    text,
    walk,
)

_BASE = "ActionController::Base"
_API = "ActionController::API"
_LIMIT = 4 * 1024 * 1024
_UNREADABLE = (OSError, Unsupported, ValueError, LookupError)


def _unique(entries, key, value):
    require(key not in entries, "ambiguous Go declaration")
    entries[key] = value


def _source(app, name):
    path = app / name
    require(path.is_file() and not path.is_symlink(), "missing Go source")
    with path.open("rb") as f:
        data = f.read(_LIMIT + 1)
    require(len(data) <= _LIMIT, "oversized Go source")
    data.decode("utf8")
    root = Parser(Language(tree_sitter_go.language())).parse(data).root_node
    require(not root.has_error, "invalid Go source")
    declarations = children(root)
    require(declarations and text(declarations[0]) == "package main", "wrong package")
    functions, variables = {}, {}
    for node in declarations:
        if node.type in {"function_declaration", "method_declaration"}:
            receiver = field(node, "receiver")
            owner = text(field(only(children(receiver)), "type")) if receiver else ""
            _unique(functions, (owner, text(field(node, "name"))), node)
        elif node.type == "var_declaration":
            spec = only(children(node))
            _unique(variables, text(field(spec, "name")), spec)
    return functions, variables


def _pairs(node, key):
    require(node.type == "literal_value", "missing literal")
    entries = {}
    for item in children(node):
        name = key(only(children(field(item, "key"))))
        _unique(entries, name, only(children(field(item, "value"))))
    return entries


def _table(spec, value_type):
    value = only(children(field(spec, "value")))
    require(
        value.type == "composite_literal"
        and text(field(value, "type")) == "map[string]" + value_type,
        "missing dispatch table",
    )
    return _pairs(field(value, "body"), literal)


def _signature(fn, parameters, result):
    return (
        text(field(fn, "parameters")).replace(" ", "") == parameters
        and text(field(fn, "result")) == result
        and field(fn, "body") is not None
    )


def _all_registrations(install):
    require(_signature(install, "(v*vm)", ""), "missing installation")
    parents, methods, names = {}, {}, set()
    for statement in function_body(install):
        call = only(children(statement))
        require(
            statement.type == "expression_statement" and call.type == "call_expression",
            "unsupported installation",
        )
        name = text(field(call, "function"))
        args = children(field(call, "arguments"))
        if name == "v.define":
            require(len(args) == 2, "invalid inheritance")
            _unique(parents, literal(args[0]), literal(args[1]))
        if name == "v.method":
            require(len(args) == 5, "invalid registration")
            owner, key, static, public, function = args
            ident = text(function)
            require(
                static.type in ("true", "false")
                and public.type in ("true", "false")
                and re.fullmatch(r"nativeMethod[0-9]+", ident)
                and ident not in names,
                "ambiguous method",
            )
            names.add(ident)
            method = (literal(owner), literal(key), static.type == "true")
            _unique(methods, method, (ident, public.type))
    return parents, methods


def _registrations(install):
    parents, methods = _all_registrations(install)
    return parents, {
        (owner, name): method
        for (owner, name, static), method in methods.items()
        if not static
    }


def _calls(fn):
    return {
        text(field(node, "function"))
        for node in walk(fn)
        if node.type == "call_expression"
    }


def _indexed(fn, table, key):
    return any(
        node.type == "index_expression"
        and text(field(node, "operand")) == table
        and text(field(node, "index")) == key
        for node in walk(fn)
    )


def _writes(fn):
    return {
        text(target)
        for node in walk(fn)
        if node.type == "assignment_statement"
        for target in children(field(node, "left"))
    }


def _self_dispatch(dispatch):
    # Only an explicit self may enter this generated helper. In particular
    # it must not fall through to the implicit request and response methods.
    fn = dispatch.get(("*frame", "invokeSelf"))
    if not fn or not _signature(fn, "(namestring,args[]any,bblock)", "any"):
        return False
    body = function_body(fn)
    return (
        text(field(fn, "receiver")) == "(c *frame)"
        and len(body) == 1
        and text(body[0]) == "return c.dispatch(c.self, name, args, b, allowPrivate)"
    )


def _runtime(app):
    web, _ = _source(app, "web.go")
    dispatch, _ = _source(app, "dispatch.go")
    handler = web["", "NewHandler"]
    require(
        {"shifted.Bind", "runtimeFor", "v.execute", "w.WriteHeader", "io.WriteString"}
        <= _calls(handler)
        and _indexed(handler, "bindings", 'route.Method+" "+route.Path'),
        "missing HTTP binding",
    )
    output = {
        text(node)
        for node in walk(handler)
        if node.type == "call_expression"
        and text(field(node, "function")) in {"w.WriteHeader", "io.WriteString"}
    }
    require(
        {"w.WriteHeader(v.status)", "io.WriteString(w, v.body)"} <= output,
        "missing HTTP response",
    )
    rack = {"w.WriteHeader(entry.status)", "io.WriteString(w, entry.text)"} <= output
    process = _calls(web["*frame", "process"])
    require(
        "install" in _calls(dispatch["", "runtimeFor"])
        and "f.process" in _calls(web["*vm", "execute"])
        and {"f.lookup", "def.body"} <= process
        and function_body(dispatch["*vm", "define"])
        and function_body(dispatch["*vm", "method"])
        and function_body(dispatch["*frame", "lookup"])
        and "c.dispatch" in _calls(dispatch["*frame", "invoke"]),
        "missing action dispatch",
    )
    calls = _calls(dispatch["*frame", "dispatch"])
    return (
        {
            name
            for name in ("head", "render")
            if "v." + name in calls
            and "v.status" in _writes(web["*vm", name])
            and (name == "head" or "v.body" in _writes(web["*vm", name]))
        },
        "frame.implicitHTML" in process,
        rack,
        _self_dispatch(dispatch),
    )


def _view(functions, ident):
    fn = functions["", ident]
    if not _signature(fn, "(c*frame)", "string"):
        return False
    body = function_body(fn)
    if not body:
        return False
    last = body[-1]
    if last.type != "return_statement":
        return False
    if text(last) == "return out.String()":
        return "out.WriteString" in _calls(fn)
    return (
        not ident.endswith("_body")
        and ident + "_body" in _calls(last)
        and _view(functions, ident + "_body")
    )


def _views(app):
    try:
        functions, variables = _source(app, "views.go")
        table = _table(variables["implicitViews"], "func(*frame) string")
        render = functions["*frame", "implicitHTML"]
        require(
            "render" in _calls(render)
            and {"v.status", "v.body"} <= _writes(render)
            and _indexed(render, "implicitViews", 'v.controller+"#"+v.action'),
            "missing view dispatch",
        )
    except _UNREADABLE:
        return set()
    valid = set()
    for target, function in table.items():
        ident = "nativeView" + target.encode().hex()
        try:
            if text(function) == ident and _view(functions, ident):
                valid.add(target)
        except _UNREADABLE:
            continue
    return valid


def _rack(binding, verb):
    if verb != "GET" or set(binding) != {"status", "media", "text"}:
        return False
    code = text(binding["status"])
    return (
        re.fullmatch(r"[2-5][0-9]{2}", code)
        and code not in {"204", "205", "304"}
        and literal(binding["media"])
        in {"text/plain; charset=utf-8", "application/json", "text/html; charset=utf-8"}
        and binding["text"].type == "interpreted_string_literal"
    )


def _paths(binding, route):
    defaults = route.get("defaults", {})
    require(isinstance(defaults, dict), "invalid route defaults")
    names = sorted(defaults)
    names.extend(re.findall(r"[:*]([^/]+)", route["path"]))
    if route.get("path_style") == "rails":
        names.append("format")
    paths = binding.get("paths")
    if paths is None or text(paths) == "[]string(nil)":
        return not names
    return (
        paths.type == "composite_literal"
        and text(field(paths, "type")) == "[]string"
        and [literal(only(children(item))) for item in children(field(paths, "body"))]
        == names
    )


def _action(binding, route, parents, methods):
    controller, _, action = route["target"].partition("#")
    owner = (
        "::".join(
            "".join(word[:1].upper() + word[1:] for word in part.split("_"))
            for part in controller.split("/")
        )
        + "Controller"
    )
    require(
        action
        and {"owner", "action"} <= binding.keys() <= {"owner", "action", "paths"}
        and literal(binding["owner"]) == owner
        and literal(binding["action"]) == action
        and _paths(binding, route),
        "mismatched action",
    )
    lineage, selected = [], None
    while owner not in {_API, _BASE}:
        require(owner not in lineage and len(lineage) < 128, "invalid ancestry")
        lineage.append(owner)
        if selected is None:
            selected = methods.get((owner, action))
        owner = parents[owner]
    require(selected and selected[1] == "true", "missing public action")
    return selected[0], owner, tuple(lineage)


def _direct_reply(statement, responses, delegate, depth):
    # The emitter puts a response call directly in a return or assignment.
    if statement.type == "return_statement":
        expressions = children(only(children(statement)))
    elif statement.type == "assignment_statement":
        expressions = children(field(statement, "right"))
    else:
        return False
    call = only(expressions)
    if call.type != "call_expression":
        return False
    method = text(field(call, "function"))
    if method not in {"c.invoke", "c.invokeSelf"}:
        return False
    args = children(field(call, "arguments"))
    if len(args) != 3 or args[2].type != "nil":
        return False
    action = literal(args[0])
    if args[1].type == "nil" and statement.type == "return_statement":
        return delegate(action, depth + 1, method == "c.invokeSelf")
    return (
        method == "c.invoke"
        and action in responses
        and text(field(args[1], "type")) == "[]any"
        and len(children(field(args[1], "body"))) == 1
    )


def _responds(body, responses, delegate, depth):
    # A render in an unused closure, dead code or one arm is insufficient.
    require(depth < 128, "nested response")
    for node in body:
        if node.type == "if_statement":
            branches = [
                _responds(statements(field(node, arm)), responses, delegate, depth + 1)
                for arm in ("consequence", "alternative")
            ]
            if False in branches:
                return False
            if all(branches):
                return True
        elif _direct_reply(node, responses, delegate, depth):
            return True
        elif node.type == "return_statement":
            return False
    # A branch without a return can continue after the conditional.
    return None


def _accepts_no_arguments(body):
    # A subclass can override a zero-argument helper with a method
    # requiring positional or keyword arguments. Check the selected body.
    for statement in body:
        if statement.type not in {"expression_statement", "short_var_declaration"}:
            continue
        for node in walk(statement):
            if node.type != "call_expression":
                continue
            name = text(field(node, "function"))
            if name not in {"checkArity", "splitKeywords"}:
                continue
            args = children(field(node, "arguments"))
            if len(args) != 3 or text(args[0]) != "args":
                return False
            expected = "0" if name == "checkArity" else "[]string{}"
            if text(args[1]) != expected:
                return False
    return True


def _resolver(functions, methods, responses, self_dispatch):
    # An inherited action still invokes helpers on the original receiver.
    replies, active = {}, set()

    def resolve(lineage, name, depth=0):
        key = (lineage, name)
        require(key not in active and depth < 128, "cyclic or deep delegation")
        if key in replies:
            return replies[key]

        def delegate(action, nested, explicit):
            if explicit and not self_dispatch:
                return False
            # Both a bare call and a literal self may use private methods.
            for owner in lineage:
                if (owner, action) in methods:
                    return resolve(lineage, methods[owner, action][0], nested)
            return False

        fn = functions["", name]
        require(_signature(fn, "(c*frame,args[]any)", "any"), "wrong action signature")
        body = function_body(fn)
        require(body, "empty function")
        require(_accepts_no_arguments(body), "required method argument")
        active.add(key)
        try:
            # The generated dispatcher resolves instance methods before
            # framework calls, even for an inherited or private override.
            builtins = {
                op
                for op in responses
                if not any((base, op) in methods for base in lineage)
            }
            replies[key] = _responds(body, builtins, delegate, depth)
            return replies[key]
        finally:
            active.remove(key)

    return resolve


def missing_go_handlers(app: Path, routes: list[dict]) -> list[int]:
    """Return one-based gaps in a bounded native snapshot. No control-flow proof."""
    try:
        functions, variables = _source(app, "actions.go")
        bindings = _table(variables["bindings"], "binding")
        parents, methods = _registrations(functions["", "install"])
        responses, html, rack, self_dispatch = _runtime(app)
    except _UNREADABLE:
        return list(range(1, len(routes) + 1))
    views = _views(app) if html else set()
    resolve = _resolver(functions, methods, responses, self_dispatch)
    missing = []
    for position, route in enumerate(routes, 1):
        try:
            verb, target = route["method"], route["target"]
            binding = _pairs(bindings[verb + " " + route["path"]], text)
            if re.fullmatch(r"rack:[0-9]+", target):
                if rack and _rack(binding, verb):
                    continue
            else:
                name, base, lineage = _action(binding, route, parents, methods)
                if base == _BASE and verb not in {"GET", "HEAD"}:
                    missing.append(position)
                    continue
                if resolve(lineage, name) or (base == _BASE and target in views):
                    continue
        except _UNREADABLE:
            pass
        missing.append(position)
    return missing
