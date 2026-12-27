"""Select literal Rails environment branches when checking a production build."""

from .model import require
from .syntax import children, field, text

_MODIFIERS = ("if_modifier", "unless_modifier")
_BRANCHES = ("if", "unless", *_MODIFIERS)
_TESTS = {"Rails.env.production?", "Rails.env.development?", "Rails.env.test?"}


def active_nodes(root):
    """Traverse only the chosen branch. Never consult the host environment."""
    pending = [root]
    while pending:
        node = pending.pop()
        if node.type not in _BRANCHES:
            yield node
            pending.extend(reversed(children(node)))
            continue
        test = text(field(node, "condition"))
        other = field(node, "alternative")
        require(
            test in _TESTS and (other is None or other.type == "else"),
            "unsupported environment branch",
        )
        active = (test == "Rails.env.production?") != node.type.startswith("unless")
        if active:
            branch = "body" if node.type in _MODIFIERS else "consequence"
            other = field(node, branch)
        if other is not None:
            pending.append(other)


def enclosing_guard(call):
    """Skip the selected guards when resolving a declaration's parent scope."""
    while call.parent:
        parent = call.parent
        if parent.type in _MODIFIERS:
            call = parent
        elif parent.type in ("then", "else") and parent.parent.type in _BRANCHES:
            call = parent.parent
        else:
            break
    return call
