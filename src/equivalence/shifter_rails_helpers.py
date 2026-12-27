"""Follow generated calls to functions from a local Go package."""

import re

from .model import require
from .shifter_rails_runtime import _args, _local, _method
from .syntax import children, field, literal, walk


def _has_value(node):
    args = children(node)
    values = children(args[0]) if len(args) == 1 else []
    while len(values) == 1 and values[0].type == "parenthesized_statements":
        values = children(values[0])
    return len(values) == 1 and values[0].type != "nil"


def _returns(statements, depth=0):
    """Return False for an invalid exit and None if execution can continue."""
    if depth > 32:
        return False
    for node in statements:
        if node.type == "return":
            return _has_value(node)
        if node.type in {"if", "unless", "elsif"}:
            other = field(node, "alternative")
            branches = (
                _returns(children(field(node, "consequence")), depth + 1),
                _returns(
                    [other] if other and other.type == "elsif" else children(other),
                    depth + 1,
                ),
            )
            if False in branches:
                return False
            if all(branches):
                return True
        elif any(n.type == "return" and not _has_value(n) for n in walk(node)):
            # A loop may exit the helper early but cannot prove a final return.
            return False
    # The generator appends nil. It must be unreachable.
    return None


class LinkedHelpers:
    """Keep unavailable registrations separate from unaffected callbacks."""

    def __init__(self):
        self.arity = {}
        self.functions = {}
        self.linked = {}

    def register(self, name, fn):
        # Ordinary entry functions can return no values. Linked Go
        # functions are limited to the subset with an explicit result.
        body = children(field(field(fn, "body"), "body"))
        returns_value = (
            _returns(body)
            if name[0] == "" and name[1].startswith("@helper")
            else any(part.type != "nil" for part in body)
        )
        valid = name not in self.arity and fn.type == "lambda" and returns_value
        params = children(field(fn, "parameters"))
        fixed = all(p.type == "identifier" for p in params)
        self.arity[name] = len(params) if valid and fixed else None
        self.functions[name] = fn
        self.linked.clear()

    def _references(self, fn):
        for node in walk(fn):
            op = _method(node)
            if op not in {"invoke", "typed_call"}:
                continue
            args = _args(node)
            require(_local(node) == op and len(args) >= 2, "invalid helper call")
            owner = literal(args[0])
            if op == "typed_call":
                require(owner and len(args) >= 3, "invalid method call")
                label = literal(args[2])
            else:
                label = literal(args[1])
                if label.startswith("@helper"):
                    require(
                        re.fullmatch(r"@helper[1-9][0-9]*", label) and not owner,
                        "invalid linked function",
                    )
                elif owner or label in {"len", "min", "max", "delete", "append"}:
                    continue
            # The receiver counts as an argument for a typed method.
            name = (owner, label)
            require(
                self.arity.get(name) == len(args) - 2
                and all(arg.type != "splat_argument" for arg in args),
                "unresolved local helper",
            )
            yield name

    def check(self, fn):
        # Validate each call site, but walk each helper body at most once.
        # A pending or failed helper stays false, so cycles also fail.
        pending = [(None, self._references(fn))]
        while pending:
            caller, calls = pending[-1]
            name = next(calls, None)
            if name is None:
                pending.pop()
                if caller is not None:
                    self.linked[caller] = True
            elif name in self.linked:
                require(self.linked[name], "cyclic or unresolved local helper")
            else:
                self.linked[name] = False
                pending.append((name, self._references(self.functions[name])))
