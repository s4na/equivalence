"""Trace generated response calls to a handler's writer parameter."""

from .model import require
from .shifter_rails_runtime import _args, _local, _method
from .syntax import children, field, literal, text

_PACKAGE_WRITES = {
    ("io", "WriteString"): 4,
    ("http", "Error"): 5,
    ("http", "NotFound"): 4,
    ("http", "Redirect"): 6,
}


def _kind(node, refs):
    if node is None:
        return None
    if node.type == "identifier":
        return refs.get(text(node))
    args = _args(node)
    if (
        _local(node) == "invoke"
        and len(args) == 3
        and tuple(map(literal, args[:2])) == ("json", "NewEncoder")
    ):
        require(_kind(args[2], refs) == "writer", "unbound encoder")
        return "encoder"
    if _local(node) == "new_reference" and len(args) == 2:
        # A wrapper may collect metrics while passing on the original writer.
        value = args[1]
        if _local(value) == "literal" and len(_args(value)) == 2:
            owner, fields = _args(value)
            if literal(owner) == literal(args[0]) and fields.type == "array":
                for pair in children(fields):
                    parts = children(pair)
                    if len(parts) == 2 and text(parts[0]) == '"ResponseWriter"':
                        require(_kind(parts[1], refs) == "writer", "invalid wrapper")
                        return "writer"
    return None


def _package(args, refs, redirect):
    package, method = map(literal, args[:2])
    if package == "fmt" and method in {"Fprint", "Fprintln", "Fprintf"}:
        require(
            len(args) >= (3 if method == "Fprintln" else 4), "missing format arguments"
        )
    elif (package, method) in _PACKAGE_WRITES:
        require(len(args) == _PACKAGE_WRITES[package, method], "invalid write arity")
        if method == "Redirect":
            require(redirect, "missing redirect runtime")
        if method in {"NotFound", "Redirect"}:
            require(_kind(args[3], refs) == "request", "unbound request")
    else:
        return False
    require(_kind(args[2], refs) == "writer", "missing package writer")
    return True


def _write(node, refs, forwarded, redirect):
    args = _args(node)
    endpoint = field(node, "receiver")
    if _local(node) == "invoke":
        return _package(args, refs, redirect)
    if _local(node) == "call":
        receiver, name, *args = args
        method = literal(name)
        if method in {"WriteHeader", "Write"}:
            require(len(args) == 1, "invalid write arity")
            require(_kind(receiver, refs) == "writer", "unbound writer")
            return True
        if method == "Encode":
            require(
                len(args) == 1 and _kind(receiver, refs) == "encoder", "invalid encoder"
            )
            return True
        if method == "ExecuteTemplate":
            require(
                len(args) == 3
                and _kind(receiver, refs) == "template"
                and _kind(args[0], refs) == "writer",
                "unbound template",
            )
            return True
        if method != "ServeHTTP":
            return False
        endpoint = receiver
    elif _method(node) != "call" or _kind(endpoint, refs) != "handler":
        return False
    require(
        len(args) == 2
        and _kind(endpoint, refs) == "handler"
        and _kind(args[0], refs) == "writer"
        and _kind(args[1], refs) == "request",
        "unbound middleware",
    )
    forwarded.add(text(endpoint))
    return True


def writes_response(fn, body, captured, templates, redirect):
    """Track straight-line aliases, ignoring calls inside uninvoked closures."""
    writer, request = map(text, children(field(fn, "parameters"))[-2:])
    refs = {name: "handler" for name in captured} | {
        name: "template" for name in templates
    }
    refs.update({writer: "writer", request: "request"})
    forwarded = set()
    responds = False
    for statement in body:
        pending = [statement]
        while pending:
            node = pending.pop()
            if node.type == "lambda":
                continue
            if node.type == "call":
                responds |= _write(node, refs, forwarded, redirect)
            if node.type == "assignment":
                left = field(node, "left")
                targets = (
                    children(left) if left.type == "left_assignment_list" else [left]
                )
                require(
                    all(text(x) not in refs for x in targets),
                    "reassigned handler value",
                )
            pending.extend(children(node))
        if (
            statement.type == "assignment"
            and field(statement, "left").type == "identifier"
        ):
            kind = _kind(field(statement, "right"), refs)
            if kind:
                refs[text(field(statement, "left"))] = kind
        if statement.type == "return":
            break
    require(set(captured) <= forwarded, "missing middleware handoff")
    return responds
