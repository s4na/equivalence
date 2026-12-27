"""Trace potential data paths through one Rails JSON action, without booting it."""

import re
from typing import NamedTuple

from .discovery import children, field, text
from .model import Unsupported, require
from .rails_expressions import bind_arguments, call, evaluate
from .rails_index import Index
from .rails_presenters import record_identity
from .rails_queries import Relations
from .rails_routes import resolve_route
from .rails_views import render_view


def _args(node):
    return children(field(node, "arguments"))


def _body(node):
    return field(node, "body")


def _block_args(node):
    return children(field(node, "parameters"))


def _instance(env):
    return {k: v for k, v in env.items() if k.startswith("@")}


class _EndPath(Exception):
    """An explicit return ended just this path through the current method."""


class _Exit(NamedTuple):
    value: int | None
    writes: dict
    variables: dict
    guards: tuple


class Trace(Relations):
    def __init__(self, root, assigns=None):
        super().__init__(root)
        self.index = Index(self)
        self.controller = None
        self.stack = {}
        self.call_arguments = {}
        self.exits = []
        self.assigns = assigns or {}
        self.inferred_assignments = {}
        # None means every path already responded. Otherwise these guards
        # control whether Rails reaches the implicit view.
        self.implicit = ()
        self.steps = 0

    def constant(self, path):
        if "::" in path:
            model, key = path.rsplit("::", 1)
            info = self.index.model(model)
        else:
            info, key = self.controller, path
        return info.constants.get(key) if info else None

    def run(self, route):
        if "possible_shadow_line" in route:
            self.gap(
                f"possible earlier route at config/routes.rb:{route['possible_shadow_line']}"
            )
        self.path = route["controller"]
        action = route["action"]
        self.controller = self.index.controller(self.path, action)
        target = self.controller.methods.get(action)
        if target is None or action in self.controller.private:
            self.gap("no public controller action")
            return self.summary(route)
        env = {}
        for callback in self.controller.callbacks:
            method = self.controller.methods.get(callback)
            if method is None:
                self.gap("unresolved callback: " + callback)
            else:
                self.invoke(callback, method, env, [], [])
                if self.implicit is None:
                    return self.summary(route)
                # The next callback and action run only on paths which have
                # not already sent a response.
                self.guards.extend(self.implicit)
                self.implicit = ()
        self.invoke(action, target, env, [], [])
        if self.implicit is not None:
            self.guards.extend(self.implicit)
            render_view(self, self.path + "/" + action, env)
        return self.summary(route)

    def invoke(self, name, method, env, args, values, receiver=None):
        if method.id in self.stack or len(self.stack) >= 20:
            self.gap("recursive or deep call", method)
            return None
        self.stack[method.id] = name
        self.call_arguments[method.id] = _block_args(method)
        local = _instance(env) if receiver is None else {"self": receiver}
        bind_arguments(self, local, self.call_arguments[method.id], args, values)
        self.exits.append([])
        depth = len(self.guards)
        try:
            value = self.expr(_body(method), local)
            self.save_exit(value, local)
        except _EndPath:
            pass
        exits = self.exits.pop()
        del self.guards[depth:]
        guards = sorted({guard for path in exits for guard in path.guards})
        self.merge_writes([path.writes for path in exits], method, guards)
        results = [path.value for path in exits if path.value is not None]
        if receiver is None:
            self.merge_locals(env, [path.variables for path in exits], method, guards)
        self.stack.pop(method.id)
        self.call_arguments.pop(method.id)
        if results:
            return self.emit("return", name, method, results)
        return None

    def save_exit(self, value, env):
        self.exits[-1].append(
            _Exit(value, self.writes.copy(), _instance(env), tuple(self.guards))
        )

    def expr(self, node, env):
        if node is None:
            return None
        self.steps += 1
        require(self.steps <= 30000, "expression limit exceeded")
        kind = node.type
        if kind in (
            "body_statement",
            "block_body",
            "then",
            "else",
            "begin",
            "argument_list",
            "parenthesized_statements",
        ):
            value = None
            for item in children(node):
                if item.type in ("rescue", "ensure", "else"):
                    self.gap("exception or alternate exit not followed", item)
                    continue
                value = self.expr(item, env)
            return value
        if kind == "return":
            if not self.exits:
                self.gap("return outside a method", node)
                return None
            arguments = next(iter(children(node)), None)
            if len(children(arguments)) > 1:
                self.gap("multiple return values", node)
            value = self.expr(arguments, env)
            result = self.emit("return", "explicit", node, [value])
            self.save_exit(result, env)
            raise _EndPath
        if kind in ("block", "do_block"):
            return self.expr(_body(node) or next(iter(children(node)), None), env)
        if kind == "binary" and text(field(node, "operator")) in (
            "&&",
            "||",
            "and",
            "or",
        ):
            return self.branch(node, env)
        if kind in ("assignment", "operator_assignment"):
            left = field(node, "left")
            if left.type == "instance_variable" and "self" in env:
                self.gap("model instance state may persist between calls", left)
            conditional = text(field(node, "operator")) in ("||=", "&&=")
            value = (
                self.branch(node, env)
                if conditional
                else self.expr(field(node, "right"), env)
            )
            if left.type not in ("identifier", "instance_variable"):
                self.gap("unsupported assignment target", node)
                return value
            key = text(left)
            parents = [value]
            if kind == "operator_assignment" and not conditional and key in env:
                parents.append(env[key])
            env[key] = self.emit("binding", key, left, parents)
            return env[key]
        if kind == "super" and "self" in env:
            self.gap("inherited getter assumed", node)
            return self.property(env["self"], next(reversed(self.stack.values())), node)
        if kind == "super" or (
            kind == "call"
            and not field(node, "receiver")
            and text(field(node, "method")) == "super"
        ):
            return self._super(node, env)
        if kind in (
            "case",
            "if",
            "unless",
            "elsif",
            "conditional",
            "if_modifier",
            "unless_modifier",
        ):
            return self.branch(node, env)
        return evaluate(self, node, env)

    def _super(self, node, env):
        current = next(reversed(self.stack), None)
        parent = self.controller.overridden.get(current) if self.controller else None
        if parent is None or "self" in env or field(node, "block"):
            self.gap("unresolved superclass call", node)
            return self.emit("unknown", "super", node)
        if node.type == "super":
            args = self.call_arguments[current]
            if any(
                arg.type not in ("identifier", "optional_parameter") for arg in args
            ):
                self.gap("unresolved forwarded arguments", node)
                return self.emit("unknown", "super", node)
            values = [env.get(text(field(arg, "name") or arg)) for arg in args]
        else:
            args = _args(node)
            values = [self.expr(arg, env) for arg in args]
        return self.invoke(self.stack[current], parent, env, args, values)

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
                    yield _body(arm), guard
            yield None, guard
            return
        cond = field(node, "condition")
        predicate = self.expr(cond, env)
        guard = self.emit("guard", node.type, cond, [predicate])
        yield field(node, "consequence") or _body(node), guard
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

    def branch(self, node, env):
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
        states = []
        for branch, guard in alternatives:
            # Evaluating a predicate can itself invoke helpers and write a row.
            before = self.writes
            previous = self.implicit
            guards.append(guard)
            self.guards.append(guard)
            local = env.copy()
            self.writes = before.copy()
            try:
                values.append(self.expr(branch, local))
                paths.append(local)
                states.append(self.writes)
            except _EndPath:
                pass
            self.writes = before
            responses.append(self.implicit)
            self.implicit = previous
            del self.guards[depth:]
        if len(set(responses)) == 1:
            self.implicit = responses[0]
        else:
            pending = [g for response in responses if response for g in response]
            self.implicit = tuple(dict.fromkeys([*guards, *pending]))
        if not paths:
            raise _EndPath
        if len(paths) < len(guards):
            self.guards.extend(dict.fromkeys(guards))
        self.merge_writes(states, node, guards)
        self.merge_locals(env, paths, node, guards)
        return self.emit("branch", node.type, node, [*values, *guards])

    def read_attribute(self, source, key, node, env):
        # Jbuilder extracts attributes from individual records, even when
        # the collection was produced by a scope with the same name.
        if source in self.fields:
            return call(self, node, env, "[]", source, [node])
        if source in self.types:
            info = self.index.model(self.types[source])
            if info and key in info.methods:
                return self.invoke(key, info.methods[key], env, [], [], source)
            if info and key in info.delegates:
                target, reader, decl = info.delegates[key]
                if decl.id in self.stack or len(self.stack) >= 20:
                    self.gap("recursive or deep delegation", decl)
                    return self.emit("unknown", key, decl, [source])
                self.stack[decl.id] = key
                try:
                    receiver = self.read_attribute(source, target, decl, env)
                    if receiver not in self.types:
                        self.gap("unresolved delegation target", decl)
                        return self.emit("unknown", key, decl, [receiver])
                    result = self.read_attribute(receiver, reader, decl, env)
                    return self.emit("return", key, decl, [result])
                finally:
                    del self.stack[decl.id]
            if info and info.record and key in ("to_key", "to_param"):
                return record_identity(self, source, info, key, node, env)
        return self.property(source, key, node)

    def iteration_source(self, source, node):
        """Resolve a retained relation when it is consumed, before the block runs."""
        origin = self.origins.get(source, source)
        if origin in self.collections:
            return self.refresh_collection(source, origin, node)
        return source

    def collection_item(self, value, node):
        if value in self.many:
            item = self.emit("binding", "element", node, [value])
            self.many.discard(item)
            return item
        if value not in self.elements:
            return value
        guards = self.nodes[value].get("guards", ())
        return self.emit("binding", "element", node, [*self.elements[value], *guards])

    def collection_guard(self, source, node):
        # The source determines multiplicity even for a constant block.
        # For a known array only its guards affect the number of items.
        controls = (
            self.nodes[source].get("guards", ())
            if source in self.elements
            else [source]
        )
        return self.emit("guard", "iteration", node, controls)

    def block(self, node, env, name, source, values, block):
        if source in self.fields and name != "tap":
            # A hash yields pairs, not records. Unknown destructuring must
            # not expand the whole hash under every block parameter.
            self.gap("unsupported hash block: " + name, block)
            return self.emit("unknown", name, node, [source, *values])
        local = env.copy()
        params = _block_args(block)
        if name != "tap" and source in self.elements and not self.elements[source]:
            if name in ("inject", "reduce"):
                return values[0] if values else self.emit("literal", "nil", node)
            return source
        if name in (
            "map",
            "sort_by",
            "group_by",
            "filter",
            "collect",
            "each",
            "select",
            "reject",
            "reduce",
            "inject",
            "tap",
        ):
            if name != "tap":
                source = self.iteration_source(source, block)
            for i, param in enumerate(params):
                parent = (
                    values[0]
                    if i == 0 and name in ("inject", "reduce") and values
                    else source
                    if name == "tap"
                    else self.collection_item(source, param)
                )
                local[text(param)] = self.emit("binding", text(param), param, [parent])
        else:
            self.gap("block result assumed: " + name, node)
        before = self.writes.copy()
        previous = self.implicit
        depth = len(self.guards)
        try:
            value = self.expr(_body(block), local)
        except _EndPath:
            if name == "tap":
                raise
            self.gap("conditional return from an iteration", block)
            self.writes = before
            self.implicit = previous
            del self.guards[depth:]
            return source
        shadowed = {text(param) for param in params}
        captured = {
            key: value_id
            for key, value_id in local.items()
            if key not in shadowed and (key in env or key.startswith("@"))
        }
        if name == "tap":
            env.update(captured)
            return source
        # A collection can be empty. Join changes to pre-existing bindings
        # and records with the state before any iteration.
        del self.guards[depth:]
        after = env | captured
        if after != env or before != self.writes or previous != self.implicit:
            guard = self.collection_guard(source, block)
            self.merge_locals(env, [env.copy(), after], block, [guard])
            self.merge_writes([before, self.writes], block, [guard])
            if previous != self.implicit:
                self.gap("conditional response from an iteration", block)
                self.implicit = previous
        if name in ("sort_by", "reject", "select", "filter"):
            # These blocks select or order existing rows. Their return value
            # controls membership or position, not the attributes of each row.
            guard = self.emit("guard", name, block, [value])
            result = self.emit("wrapper", name, node, [source, guard])
            # Enumerable returns an array here. A later iteration over this
            # snapshot must not pick up writes to the original association.
            if self.origins.get(result) in self.collections:
                self.origins.pop(result)
            return result
        if name == "each":
            return source
        if name in ("map", "collect"):
            guard = self.collection_guard(source, block)
            return self.emit("wrapper", name, node, [value, guard])
        if name == "group_by":
            self.gap("dynamic grouped JSON keys", block)
            guard = self.emit("guard", name, block, [value])
            return self.emit("transform", name, node, [source, guard])
        if name in ("inject", "reduce"):
            # With no block invocation Ruby returns the seed, or the sole
            # element for an unseeded reduction of a one-element collection.
            initial = values[0] if values else self.collection_item(source, node)
            guard = self.emit("guard", name, block, [source])
            return self.emit("wrapper", name, node, [initial, value, guard])
        return self.emit("wrapper", name, node, [value])


def trace_rails(root, endpoint, *, wrappers=(), assigns=None):
    """Return candidate dependencies for a JSON endpoint. No application execution."""
    require(
        all(
            re.fullmatch(r"[a-z_]\w*", k) and re.fullmatch(r"@[a-z_]\w*", v)
            for k, v in (assigns or {}).items()
        ),
        "expected helper=@variable",
    )
    trace = Trace(root, assigns)
    route = None
    try:
        route = resolve_route(root, endpoint, wrappers)
        result = trace.run(route)
    except (Unsupported, RecursionError, UnicodeDecodeError, OSError) as exc:
        trace.gap(
            str(exc)
            if isinstance(exc, Unsupported)
            else "unreadable or excessive source"
        )
        result = trace.summary(route)
    return {
        **result,
        "assumed_transparent": sorted(set(wrappers)),
        "assumed_assignments": trace.assigns | trace.inferred_assignments,
    }
