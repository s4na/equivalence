"""Trace potential data paths through one Rails JSON action, without booting it."""

import re

from .model import Unsupported, require
from .rails_action_trace import run_action
from .rails_branches import Branches, EndPath, pending_response
from .rails_expressions import bind_arguments, call, evaluate, read_model_attribute
from .rails_index import Index
from .rails_queries import Relations
from .rails_routes import resolve_route
from .syntax import children, field, text


def _args(node):
    return children(field(node, "arguments"))


def _body(node):
    return field(node, "body")


def _block_args(node):
    return children(field(node, "parameters"))


class Trace(Branches, Relations):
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
        self.before_method = None
        self.in_after = False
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
        self.action_template = self.path + "/" + action
        self.controller = self.index.controller(self.path, action)
        target = self.controller.methods.get(action)
        if target is None or action in self.controller.private:
            self.gap("no public controller action")
            return self.summary(route)
        run_action(self, action, target)
        return self.summary(route)

    @staticmethod
    def instance_variables(env):
        """Controller methods and templates share only instance variables."""
        return {k: v for k, v in env.items() if k.startswith("@")}

    def invoke(self, name, method, env, args, values, receiver=None):
        if method.id in self.stack or len(self.stack) >= 20:
            self.gap("recursive or deep call", method)
            return None
        self.stack[method.id] = name
        self.call_arguments[method.id] = _block_args(method)
        local = self.instance_variables(env) if receiver is None else {"self": receiver}
        bind_arguments(self, local, self.call_arguments[method.id], args, values)
        self.exits.append([])
        depth = len(self.guards)
        try:
            tail = () if method.id == self.before_method else None
            value = self.expr(_body(method), local, tail=tail)
            self.save_exit(value, local)
        except EndPath:
            pass
        exits = self.exits.pop()
        del self.guards[depth:]
        guards = sorted({guard for path in exits for guard in path.guards})
        if method.id == self.before_method:
            # A return exits this callback, but only a response halts the chain.
            self.implicit = pending_response(guards, [path.implicit for path in exits])
            exits = [path for path in exits if path.implicit is not None]
        self.merge_writes([path.writes for path in exits], method, guards)
        results = [path.value for path in exits if path.value is not None]
        if receiver is None:
            self.merge_locals(env, [path.variables for path in exits], method, guards)
        self.stack.pop(method.id)
        self.call_arguments.pop(method.id)
        if results:
            return self.emit("return", name, method, results)
        return None

    def identifier(self, name, node, env):
        if name in env:
            return env[name]
        if "self" in env:
            return call(self, node, env, name, env["self"], [])
        if name == "params":
            key = self.emit("parameter group", "params", node, [])
            self.prefixes[key] = []
            return key
        if self.controller and name in self.controller.methods:
            return self.invoke(name, self.controller.methods[name], env, [], [])
        self.gap("unresolved binding: " + name, node)
        return self.emit("unknown", name, node, [])

    def expr(self, node, env, *, tail=None):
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
            return self._sequence(children(node), env, tail)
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
            raise EndPath
        if kind in ("block", "do_block"):
            return self.expr(_body(node) or next(iter(children(node)), None), env)
        if kind == "binary" and text(field(node, "operator")) in (
            "&&",
            "||",
            "and",
            "or",
        ):
            return self.branch(node, env, tail)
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
            return self.branch(node, env, tail)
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

    def read_attribute(self, source, key, node, env):
        # Jbuilder extracts attributes from individual records, even when
        # the collection was produced by a scope with the same name.
        if source in self.fields:
            return call(self, node, env, "[]", source, [node])
        if source in self.types:
            return read_model_attribute(self, source, key, node, env)
        return self.property(source, key, node)

    def collection_guard(self, source, node):
        # The source determines multiplicity even for a constant block.
        # For a known array only its guards affect the number of items.
        controls = (
            self.nodes[source].get("guards", ())
            if source in self.elements
            else [source]
        )
        return self.emit("guard", "iteration", node, controls)

    def evaluate_block(self, block, env, local, source, *, tap):
        """Join the possible exits and captured state of one block invocation."""
        before = self.writes.copy()
        previous = self.implicit
        depth = len(self.guards)
        try:
            value = self.expr(_body(block), local)
        except EndPath:
            if tap:
                raise
            self.gap("conditional return from an iteration", block)
            self.writes = before
            self.implicit = previous
            del self.guards[depth:]
            return False, None
        shadowed = {text(param) for param in _block_args(block)}
        captured = {
            key: value_id
            for key, value_id in local.items()
            if key not in shadowed and (key in env or key.startswith("@"))
        }
        if tap:
            env.update(captured)
            return True, value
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
        return True, value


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
