"""Evaluate Ruby values and bind arguments in a Rails trace environment."""

from .discovery import children, field, text
from .model import require
from .rails_calls import Call, dispatch
from .rails_collections import append_items
from .rails_params import name_of, parameters
from .rails_presenters import reflection
from .rails_views import response


def bind_arguments(ctx, local, params, args, values):
    """Bind in declaration order so defaults can see earlier parameters."""
    named = {
        name_of(field(a, "key")): v for a, v in zip(args, values) if a.type == "pair"
    }
    pos = iter(v for a, v in zip(args, values) if a.type != "pair")
    for param in params:
        key = text(field(param, "name") or param)
        if param.type == "keyword_parameter":
            val = named.get(key)
        elif param.type in ("identifier", "optional_parameter"):
            val = next(pos, None)
        else:
            ctx.gap("unsupported method parameter", param)
            continue
        if val is None:
            val = ctx.expr(field(param, "value"), local)
        if val is None:
            ctx.gap("missing argument", param)
        local[key] = ctx.emit("argument", key, param, [val])


def evaluate(ctx, node, env):
    """Read a value after the trace has handled control flow and assignment."""
    kind = node.type
    if kind in ("identifier", "instance_variable", "self"):
        if kind == "instance_variable" and "self" in env:
            ctx.gap("model instance state may persist between calls", node)
        return _identifier(ctx, text(node), node, env)
    if kind in ("constant", "scope_resolution"):
        name = text(node)
        key = ctx.emit("constant", name, node, [])
        if ctx.index.model(name):
            ctx.types[key] = name
        return key
    if kind == "element_reference":
        source = ctx.expr(field(node, "object"), env)
        return call(ctx, node, env, "[]", source, children(node)[1:])
    if kind == "call":
        return _method(ctx, node, env)
    if kind == "hash":
        entries = children(node)
        value = ctx.mapping("hash", node, ctx.pairs(entries, env))
        # A plain Ruby hash distinguishes symbol keys from strings.
        keys = ctx.literal_keys[value] = {}
        for entry in entries:
            key = field(entry, "key")
            name = name_of(key)
            if name is not None:
                if name in keys and keys[name] != (key.type == "string"):
                    ctx.gap("ambiguous string and symbol keys", entry)
                keys[name] = key.type == "string"
        return value
    if kind == "pair":
        return ctx.pair_value(node, env)
    if kind in ("array", "symbol_array", "string_array"):
        items = [ctx.expr(item, env) for item in children(node)]
        value = ctx.emit("transform", "array", node, items)
        ctx.elements[value] = items
        return value
    if kind in (
        "binary",
        "unary",
        "range",
        "interpolation",
        "string",
        "regex",
        "delimited_symbol",
        "bare_string",
        "bare_symbol",
    ):
        return _operator(ctx, node, env)
    if kind in (
        "integer",
        "float",
        "true",
        "false",
        "nil",
        "simple_symbol",
    ):
        return ctx.emit("literal", name_of(node) or kind, node)
    ctx.gap("unsupported expression: " + kind, node)
    return ctx.emit("unknown", kind, node)


def _identifier(ctx, name, node, env):
    if name in env:
        return env[name]
    if "self" in env:
        return call(ctx, node, env, name, env["self"], [])
    if name == "params":
        key = ctx.emit("parameter group", "params", node, [])
        ctx.prefixes[key] = []
        return key
    if ctx.controller and name in ctx.controller.methods:
        return ctx.invoke(name, ctx.controller.methods[name], env, [], [])
    ctx.gap("unresolved binding: " + name, node)
    return ctx.emit("unknown", name, node, [])


def _method(ctx, node, env):
    name = text(field(node, "method"))
    receiver = field(node, "receiver")
    args = children(field(node, "arguments"))
    if (
        ("request" not in env or text(receiver).startswith("self."))
        and "self" not in env
        and ctx.controller
        and "request" not in ctx.controller.methods
        and not args
        and not field(node, "block")
        and (
            (name == "raw_post" and text(receiver) in ("request", "self.request"))
            or (
                name == "read"
                and text(receiver) in ("request.body", "self.request.body")
            )
        )
    ):
        if name == "read":
            ctx.gap("request stream position unknown", node)
        return ctx.emit("input", "@request.body", node)
    if receiver is None and name in ("render", "head", "respond_to"):
        response(ctx, name, node, env)
        return None
    if name in ("find", "detect") and field(node, "block"):
        result = reflection(ctx, node, env)
        if result is not None:
            return result
    source = ctx.expr(receiver, env) if receiver else env.get("self")
    if text(field(node, "operator")) == "&.":
        # The receiver is evaluated once. Keep the possible call and
        # its dependencies, but do not certify its conditional effects.
        ctx.gap("safe navigation may skip the call", node)
        guard = ctx.emit("guard", "not nil", receiver, [source])
        depth = len(ctx.guards)
        ctx.guards.append(guard)
        try:
            value = call(ctx, node, env, name, source, args)
        finally:
            del ctx.guards[depth:]
        return ctx.emit("branch", "&.", node, [value, guard])
    return call(ctx, node, env, name, source, args)


def call(ctx, node, env, name, source, args):
    """Resolve parameter paths before evaluating any ordinary arguments."""
    if source is not None:
        result = parameters(ctx, node, name, source, args, env)
        if result is not None:
            return result
    values = [ctx.expr(a, env) for a in args]
    return dispatch(ctx, env, Call(node, name, source, args, values))


def _operator(ctx, node, env):
    kind = node.type
    op = text(field(node, "operator")) or kind
    if op == "<<":
        source = ctx.expr(field(node, "left"), env)
        item = ctx.expr(field(node, "right"), env)
        if source in ctx.elements:
            return append_items(ctx, node, source, [item])
        ctx.gap("possible mutation with <<", node)
        return ctx.emit("transform", op, node, [source, item])
    operands = [ctx.expr(n, env) for n in children(node) if n.type != "string_content"]
    result = ctx.emit("transform", op, node, operands)
    if kind == "binary" and any(v in ctx.elements or v in ctx.fields for v in operands):
        if op == "+" and all(
            isinstance(ctx.elements.get(v), list) and not ctx.nodes[v].get("guards")
            for v in operands
        ):
            # Concatenation allocates a new array. Limit cumulative
            # expansion even when the same array is doubled repeatedly.
            ctx.steps += sum(len(ctx.elements[v]) for v in operands)
            require(ctx.steps <= 30000, "expression limit exceeded")
            ctx.elements[result] = [item for v in operands for item in ctx.elements[v]]
        else:
            ctx.gap("unresolved container operator: " + op, node)
    return result
