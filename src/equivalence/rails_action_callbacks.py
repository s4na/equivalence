"""Resolve named controller callbacks for one action, in declaration order."""

from collections import OrderedDict
from dataclasses import dataclass

from tree_sitter import Node

from .rails_names import literal_names
from .rails_params import name_of, options
from .syntax import children, field, text

CALLBACKS = {
    f"{prefix}{phase}_action"
    for prefix in ("", "append_", "prepend_", "skip_")
    for phase in ("before", "around", "after")
}


def _applies(action, opts, *, skip):
    """Rails inverts each skipped filter separately when merging conditions."""
    unknown = bool(opts.keys() - {"only", "except", "raise", "prepend"})
    if "prepend" in opts and text(opts["prepend"]) not in ("true", "false"):
        unknown = True
    selected = []
    for option in ("only", "except"):
        if option in opts:
            value = opts[option]
            names = literal_names(value)
            if value is None or not all(names):
                unknown = True
            else:
                selected.append((action in names) == (option == "only"))
    if skip and any(selected):
        return True
    if not skip and not all(selected):
        return False
    if unknown:
        return None
    return not selected or not skip


@dataclass(frozen=True)
class Condition:
    kind: str
    name: str
    node: Node


@dataclass(frozen=True)
class Callback:
    phase: str
    name: str
    node: Node
    condition: Condition | None


def _condition(action, opts, skip):
    """Follow one symbol predicate only when every other filter is resolved."""
    kinds = opts.keys() & {"if", "unless"}
    if len(kinds) != 1:
        return None
    kind = kinds.pop()
    predicate = opts[kind]
    if predicate is None or predicate.type != "simple_symbol":
        return None
    other = {key: value for key, value in opts.items() if key != kind}
    if _applies(action, other, skip=skip) is None:
        return None
    if skip:
        kind = "unless" if kind == "if" else "if"
    return Condition(kind, name_of(predicate), predicate)


@dataclass
class _Entry:
    node: Node
    active: bool | None
    condition: Condition | None


class ActionCallbacks:
    def __init__(self, ctx, action):
        self.ctx = ctx
        self.action = action
        self.entries: OrderedDict[tuple[str, str], _Entry] = OrderedDict()

    def register(self, node, method, defaults):
        raw = children(field(node, "arguments"))
        args = [a for a in raw if a.type != "pair"]
        keywords = options(raw)
        opts = {**defaults, **keywords}
        skip = method.startswith("skip_")
        active = _applies(self.action, opts, skip=skip)
        condition = _condition(self.action, opts, skip) if active is None else None
        phase = method.split("_")[-2]
        names = [name_of(a) for a in args if a.type == "simple_symbol"]
        if text(field(node, "receiver")) not in ("", "self"):
            self.ctx.gap("unresolved controller callback receiver", node)
            return
        if len(args) + len(keywords) != len(raw) or any(
            field(a, "key").type not in ("hash_key_symbol", "simple_symbol")
            for a in raw
            if a.type == "pair"
        ):
            self.ctx.gap("ambiguous controller callback options", node)
            active = condition = None
        if not names or len(names) != len(args) or field(node, "block"):
            if active is not False:
                self.ctx.gap("unsupported controller callback: " + method, node)
            condition = None
            if len(names) != len(args):
                active = None
        for name in names:
            key = phase, name
            if skip:
                self._skip(key, node, method, opts, active, condition)
            else:
                # Re-registering a symbol replaces even an inherited filter
                # which used different action restrictions.
                self.entries[key] = _Entry(node, active, condition)
                first = (
                    method.startswith("prepend_") or text(opts.get("prepend")) == "true"
                )
                self.entries.move_to_end(key, last=not first)

    def _skip(self, key, node, method, opts, active, condition):
        # Rails looks up the registration while loading the controller,
        # before applying any per-action restrictions.
        entry = self.entries.get(key)
        if entry is None:
            if text(opts.get("raise")) != "false":
                self.ctx.gap("missing controller callback: " + method, node)
        elif active is False:
            return
        elif active and not (opts.keys() & {"only", "except", "if", "unless"}):
            del self.entries[key]
        elif active:
            entry.active = False
        elif entry.active is not False:
            entry.condition = condition if entry.active else None
            entry.node = node
            entry.active = None

    def resolve(self):
        """Keep actionable candidates and record uncertainty after replacements."""
        callbacks = []
        for (phase, name), entry in self.entries.items():
            if entry.active is False:
                continue
            if phase == "around":
                method = text(field(entry.node, "method"))
                self.ctx.gap("unsupported controller callback: " + method, entry.node)
                continue
            if entry.active is None:
                self.ctx.gap("conditional or dynamic callback", entry.node)
                if entry.condition is None:
                    continue
            if phase == "after":
                method = text(field(entry.node, "method"))
                self.ctx.gap("unverified controller callback: " + method, entry.node)
            callbacks.append(Callback(phase, name, entry.node, entry.condition))
        return callbacks
