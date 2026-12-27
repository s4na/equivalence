"""Check direct calls to the generated functions from a local Go package."""

import re

from .model import require
from .shifter_rails_runtime import _args, _local, _method
from .syntax import children, field, literal, walk


def _returns(statements, depth=0):
    # A generated function ends with nil even when Go returns a value.
    # Track both fallthrough and explicit values: an early error return
    # cannot stand in for a missing success path.
    if depth > 32:
        return False, False
    value = False
    for node in statements:
        if node.type == "return":
            args = children(node)
            values = children(args[0]) if len(args) == 1 else []
            return True, value or (len(values) == 1 and values[0].type != "nil")
        if node.type == "if":
            yes, left = _returns(children(field(node, "consequence")), depth + 1)
            no, right = _returns(children(field(node, "alternative")), depth + 1)
            value |= left or right
            if yes and no:
                return True, value
    return False, value


class LinkedHelpers:
    """Keep unavailable registrations separate from unaffected callbacks."""

    def __init__(self):
        self.arity = {}

    def register(self, name, fn):
        ends, returns_value = _returns(children(field(field(fn, "body"), "body")))
        valid = (
            name not in self.arity and fn.type == "lambda" and ends and returns_value
        )
        params = children(field(fn, "parameters"))
        fixed = all(p.type == "identifier" for p in params)
        self.arity[name] = len(params) if valid and fixed else None

    def check(self, fn):
        for node in walk(fn):
            if _method(node) != "invoke":
                continue
            args = _args(node)
            if len(args) < 2 or args[1].type != "string":
                continue
            name = literal(args[1])
            if not name.startswith("@helper"):
                continue
            require(
                _local(node) == "invoke"
                and literal(args[0]) == ""
                and re.fullmatch(r"@helper[1-9][0-9]*", name)
                and self.arity.get(name) == len(args) - 2
                and all(arg.type != "splat_argument" for arg in args[2:]),
                "unresolved local helper",
            )
