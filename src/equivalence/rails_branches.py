"""Track branches, explicit returns and the remainder of a Rails callback."""

from typing import NamedTuple

from .syntax import children, field, text


class EndPath(Exception):
    """An explicit return ended just this path through the current method."""


class PathState(NamedTuple):
    """A path's values and guards. A completed response sets implicit to None."""

    value: int | None
    writes: dict
    variables: dict
    guards: tuple
    implicit: tuple | None


def pending_response(guards, responses):
    """Find which guards decide whether an action or implicit view can run."""
    if not responses:
        return None
    if len(set(responses)) == 1:
        return responses[0]
    pending = [g for response in responses if response for g in response]
    return tuple(dict.fromkeys([*guards, *pending]))


class Branches:
    """Trace statement lists and keep return paths apart until they join.

    The evaluator provides expr, emit and gap. It also owns the current
    call stack, guards and record writes. On a before callback, tail holds
    each enclosing list and its next statement, innermost first.
    """

    def save_exit(self, value, env):
        self.exits[-1].append(
            PathState(
                value,
                self.writes.copy(),
                self.instance_variables(env),
                tuple(self.guards),
                self.implicit,
            )
        )

    def _sequence(self, items, env, tail=None):
        value = None
        for i, item in enumerate(items):
            if item.type in ("rescue", "ensure", "else"):
                self.gap("exception or alternate exit not followed", item)
                continue
            # A before callback can respond inside nested statement lists.
            # Preserve the remaining statements, innermost first, by reference.
            rest = tail
            if tail is not None and i + 1 < len(items):
                rest = ((items, i + 1), *tail)
            value = self.expr(item, env, tail=rest)
        return value

    def _after_response(self, node, path, tail):
        """Follow writes after a response, stopping at return or the callback end."""
        if tail is None:
            self.gap("conditional response within a callback expression", node)
            return
        if not tail:
            return
        self.gap("statements after a conditional callback response", node)
        saved = self.implicit, self.writes, self.guards
        self.implicit, self.writes, self.guards = None, path.writes, list(path.guards)
        # Returns here cannot affect entry to the action. The response
        # already rules out this entire path at the callback boundary.
        self.exits.append([])
        try:
            for items, start in tail:
                self._sequence(items[start:], path.variables)
        except EndPath:
            pass
        finally:
            self.exits.pop()
            self.implicit, self.writes, self.guards = saved

    def alternatives(self, node, env):
        if node.type == "case":
            # Later arms depend on earlier patterns failing to match.
            guard = self.emit(
                "guard", "case", node, [self.expr(field(node, "value"), env)]
            )
            for arm in children(node):
                if arm.type == "else":
                    yield arm, guard
                    return
                if arm.type == "when":
                    matches = [
                        self.expr(item, env)
                        for pattern in children(arm)
                        if pattern.type == "pattern"
                        for item in children(pattern)
                    ]
                    guard = self.emit("guard", "when", arm, [guard, *matches])
                    yield field(arm, "body"), guard
            yield None, guard
            return
        cond = field(node, "condition")
        predicate = self.expr(cond, env)
        guard = self.emit("guard", node.type, cond, [predicate])
        yield field(node, "consequence") or field(node, "body"), guard
        yield field(node, "alternative"), guard

    def merge_locals(self, env, paths, node, guards):
        for key in sorted(set().union(*paths)):
            values = [path.get(key) for path in paths]
            if len(set(values)) == 1:
                env[key] = values[0]
            else:
                env[key] = self.emit("merge", key, node, [*values, *guards])
                if None in values:
                    self.gap("conditional binding: " + key, node)

    def branch(self, node, env, tail=None):
        values = []
        if node.type in ("binary", "operator_assignment"):
            # The left operand is evaluated once. Its value is returned when
            # the right operand (including any side effects) is skipped.
            left = field(node, "left")
            if node.type == "operator_assignment" and text(left) not in env:
                if text(field(node, "operator")) == "||=":
                    return self.expr(field(node, "right"), env)
                return self.emit("literal", "nil", left)
            predicate = self.expr(left, env)
            values.append(predicate)
            guard = self.emit("guard", text(field(node, "operator")), left, [predicate])
            alternatives = ((field(node, "right"), guard), (None, guard))
        else:
            alternatives = self.alternatives(node, env)
        paths = []
        guards = []
        depth = len(self.guards)
        responses = []
        before_action = self.before_method is not None and self.before_method == next(
            reversed(self.stack)
        )
        for branch, guard in alternatives:
            # Evaluating a predicate can itself invoke helpers and write a row.
            before = self.writes
            previous = self.implicit
            guards.append(guard)
            self.guards.append(guard)
            local = env.copy()
            self.writes = before.copy()
            try:
                value = self.expr(branch, local, tail=tail)
                paths.append(
                    PathState(
                        value, self.writes, local, tuple(self.guards), self.implicit
                    )
                )
                responses.append(self.implicit)
            except EndPath:
                # A before callback joins explicit returns at its method exit.
                if not before_action:
                    responses.append(self.implicit)
            self.writes = before
            self.implicit = previous
            del self.guards[depth:]
        self.implicit = pending_response(guards, responses)
        if not paths:
            raise EndPath
        if len(paths) < len(guards):
            self.guards.extend(dict.fromkeys(guards))
        if (
            self.before_method is not None
            and self.implicit is not None
            and None in responses
        ):
            # A response prevents the action, but the callback keeps running.
            if before_action:
                for path in paths:
                    if path.implicit is None:
                        self._after_response(node, path, tail)
                paths = [p for p in paths if p.implicit is not None]
                self.guards.extend(self.implicit)
            else:
                self.gap("conditional response in a before callback helper", node)
        values.extend(p.value for p in paths)
        self.merge_writes([p.writes for p in paths], node, guards)
        self.merge_locals(env, [p.variables for p in paths], node, guards)
        return self.emit("branch", node.type, node, [*values, *guards])
