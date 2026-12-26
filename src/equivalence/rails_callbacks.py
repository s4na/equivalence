"""Follow simple, unconditional model callback declarations in lifecycle order."""

from .discovery import children, field, text, walk
from .rails_builders import store_members
from .rails_params import name_of


def assignment(info, declaration):
    if declaration.id in info.conditional_callbacks:
        return None
    args = children(field(declaration, "arguments"))
    method = field(declaration, "block")
    if len(args) == 1 and not method:
        method = info.methods.get(name_of(args[0]))
    elif args:
        return None
    body = children(field(method, "body"))
    if len(body) != 1 or children(field(method, "parameters")):
        return None
    expr = body[0]
    left = field(expr, "left")
    if (
        expr.type not in ("operator_assignment", "assignment")
        or text(field(expr, "operator")) not in ("", "=", "||=")
        or left.type != "call"
        or text(field(left, "receiver")) != "self"
        or field(left, "arguments")
        or any(n.type in ("block", "do_block", "return") for n in walk(expr))
    ):
        return None
    key = text(field(left, "method"))
    if key + "=" in info.methods or key in info.associations:
        return None
    return key, expr


def stage(ctx, info, record, column, value, node):
    ctx.writes[record, column] = value
    for reader, member in store_members(ctx, info, record, column, value, node):
        ctx.writes[record, reader] = member


def apply_callbacks(ctx, info, receiver, phases, attributes):
    """Stage candidate values before emitting the write, without modifying aliases."""
    handled = set()
    record = ctx.origins.get(receiver, receiver)
    previous = ctx.writes
    ctx.writes = previous.copy()
    try:
        supplied = {}
        for name, value in attributes.items():
            column, value = ctx.pending_column(info, name, value, None)
            supplied.setdefault(column, []).append(name)
            stage(ctx, info, record, column, value, None)
        for phase in phases:
            for _, declaration in info.model_callbacks:
                if text(field(declaration, "method")) != phase:
                    continue
                action = assignment(info, declaration)
                if not action or declaration.id in ctx.stack or len(ctx.stack) >= 20:
                    continue
                key, expr = action
                column = ctx.column_name(info, key, expr)
                old = ctx.writes.get((record, column))
                if (
                    expr.type == "operator_assignment"
                    and old is not None
                    and ctx.nodes[old]["kind"] == "literal"
                    and ctx.nodes[old]["label"] in ("integer", "float", "true")
                    and key not in info.methods
                ):
                    handled.add(declaration.id)
                    continue
                ctx.stack[declaration.id] = phase
                try:
                    values = []
                    if expr.type == "operator_assignment":
                        values.append(ctx.read_attribute(receiver, key, expr, {}))
                    values.append(ctx.expr(field(expr, "right"), {"self": receiver}))
                    result = ctx.emit("callback", key, expr, values)
                    if expr.type == "operator_assignment":
                        ctx.nodes[result]["conditional"] = True
                    elif column in info.stores and values[-1] in ctx.fields:
                        ctx.fields[result] = ctx.fields[values[-1]]
                    # Replaying an older alias after this assignment would
                    # undo the last callback that wrote the same column.
                    for name in supplied.pop(column, ()):
                        del attributes[name]
                    for reader in info.stores.get(column, ()):
                        attributes.pop(reader, None)
                        supplied.pop(reader, None)
                    attributes.pop(column, None)
                    attributes[column] = result
                    stage(ctx, info, record, column, result, expr)
                    handled.add(declaration.id)
                finally:
                    del ctx.stack[declaration.id]
    finally:
        ctx.writes = previous
    return handled


def prepare_write(ctx, info, method, node, receiver, attributes):
    action = method.removesuffix("!")
    if (
        action not in ("create", "update")
        or not info.model_callbacks
        or any(key.isdigit() for key in attributes)
    ):
        return set()
    if action == "create":
        model = ctx.types[receiver]
        receiver = ctx.emit("record", "pending insert", node)
        ctx.types[receiver] = model
    phases = ("before_validation", "before_save", "before_" + action)
    return apply_callbacks(ctx, info, receiver, phases, attributes)


def validate(ctx, info, source, node):
    attributes = {}
    handled = apply_callbacks(ctx, info, source, ("before_validation",), attributes)
    for event, decl in info.model_callbacks:
        if event in ("validation", "*") and decl.id not in handled:
            ctx.gap("untraced validation callback", decl)
    record = ctx.origins.get(source, source)
    for name, value in attributes.items():
        stage(ctx, info, record, ctx.column_name(info, name, node), value, node)
    ctx.gap("validation outcome not inferred", node)
    return ctx.emit("transform", "valid?", node, [source, *attributes.values()])
