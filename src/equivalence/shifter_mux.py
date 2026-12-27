"""Trace a generated Ruby mux through locals, a single owner field and helpers."""

from .model import require
from .shifter_rails_runtime import _args, _local
from .syntax import children, field, literal, only, text


def _fresh(expr):
    """An empty field name denotes a direct mux. None means no constructor."""
    if _local(expr) == "new_reference":
        _, expr = _args(expr)
    member = ""
    if _local(expr) == "literal":
        _, entries = _args(expr)
        if entries.type != "array" or len(children(entries)) != 1:
            return None
        pair = only(children(entries))
        if pair.type != "array" or len(children(pair)) != 2:
            return None
        name, expr = children(pair)
        member = literal(name)
        require(member, "missing mux field")
    if _local(expr) == "invoke" and len(_args(expr)) == 2:
        pkg, name = _args(expr)
        if literal(pkg) == "http" and literal(name) == "NewServeMux":
            return member
    return None


class Mux:
    """All tracked aliases must refer to the same constructor in the factory."""

    def __init__(self, inherited=None):
        self._aliases = dict([inherited]) if inherited else {}
        self._created = inherited is not None
        self._default = False

    def _reference(self, expr):
        if expr.type == "identifier":
            return self._aliases.get(text(expr))
        if _local(expr) == "get":
            obj, name = _args(expr)
            if obj.type == "identifier" and self._aliases.get(text(obj)) == literal(
                name
            ):
                return ""
        return None

    def assign(self, statement):
        lhs = field(statement, "left")
        rhs = field(statement, "right")
        if lhs.type != "identifier":
            require(
                lhs.type == "left_assignment_list"
                and all(text(n) not in self._aliases for n in children(lhs)),
                "ambiguous mux assignment",
            )
            return
        name = text(lhs)
        if _local(rhs) == "receiver_ref":
            _, rhs = _args(rhs)
        member = _fresh(rhs)
        if member is not None:
            require(not self._created and not self._default, "multiple mux instances")
            self._created = True
        else:
            member = self._reference(rhs)
        if member is not None:
            self._aliases[name] = member
        else:
            self._aliases.pop(name, None)

    def parameter(self, args, fn):
        names = children(field(fn, "parameters"))
        candidates = [
            (text(name), member)
            for name, arg in zip(names, args, strict=True)
            if (member := self._reference(arg)) is not None
        ]
        return only(candidates)

    def register(self, receiver):
        if receiver is None:
            require(not self._created, "unrelated default mux")
            self._default = True
        else:
            require(self._reference(receiver) == "", "registration on another mux")

    def handoff(self, value, *, listener):
        if listener and value.type == "nil":
            require(not self._created, "listener lost mux")
        else:
            require(self._reference(value) == "", "missing mux handoff")
