"""Resolve record arguments consumed by Rails route and reflection helpers."""

from .discovery import children, field, text
from .rails_params import name_of


def record_identity(ctx, item, info, reader, node, env):
    """Direct identity calls and generated links use the same key projection."""
    key = ctx.read_attribute(item, "id", node, env)
    if reader == "to_key":
        result = ctx.emit("transform", reader, node, [key])
        ctx.elements[result] = (key,)
        return result
    if info.param_attribute:
        if info.param_attribute == reader:
            ctx.gap("recursive route key", node)
            return key
        suffix = ctx.read_attribute(item, info.param_attribute, node, env)
        return ctx.emit("transform", reader, node, [key, suffix])
    return key


def route_arguments(ctx, name, values, node, env):
    """A route segment uses to_param, not every value written on create."""
    result = []
    for value in values:
        if (
            name in ("url_for", "polymorphic_path", "polymorphic_url")
            and value in ctx.elements
        ):
            items = ctx.elements[value]
            result.extend(ctx.nodes[value].get("guards", ()))
        else:
            items = [value]
        for item in items:
            if item not in ctx.types or not ctx.record_receiver(item):
                result.append(item)
                continue
            info = ctx.index.model(ctx.types[item])
            if not info or not info.record:
                result.append(item)
            else:
                result.append(ctx.read_attribute(item, "to_param", node, env))
    return result


def reflection(ctx, node, env):
    """Select a declared association only for an unambiguous class predicate."""
    call = field(node, "receiver")
    if text(field(call, "method")) != "reflect_on_all_associations":
        return None
    owner = field(call, "receiver")
    if text(owner) == "self.class":
        model = ctx.types.get(env.get("self"))
    elif owner and owner.type in ("constant", "scope_resolution"):
        model = text(owner)
    else:
        return None
    info = ctx.index.model(model) if model else None
    if not info or "reflect_on_all_associations" in info.class_methods:
        return None
    args = children(field(call, "arguments"))
    if len(args) > 1 or args and not name_of(args[0]):
        return None
    block = field(node, "block")
    params = children(field(block, "parameters"))
    body = children(field(block, "body"))
    if len(params) > 1 or len(body) != 1 or field(node, "arguments"):
        return None
    test = body[0]
    if test.type != "binary" or text(field(test, "operator")) != "==":
        return None
    reader, target = field(test, "left"), field(test, "right")
    if reader.type != "call":
        reader, target = target, reader
    # Ruby also accepts an implicit block argument (_1, or it in 3.4+).
    if field(block, "parameters") is None:
        bindings = {"_1", "it"} - env.keys()
    else:
        bindings = {text(param) for param in params if param.type == "identifier"}
    if (
        target.type not in ("constant", "scope_resolution")
        or text(field(reader, "method")) != "klass"
        or text(field(reader, "receiver")) not in bindings
        or field(reader, "arguments")
        or field(reader, "block")
    ):
        return None
    candidates = [
        key
        for key, (kind, klass) in info.reflections.items()
        if klass == text(target).removeprefix("::")
        and (not args or kind == name_of(args[0]))
    ]
    if len(candidates) != 1:
        ctx.gap("ambiguous or missing reflected association", node)
        return None
    return ctx.emit("reflection", candidates[0], node)


def reflected_name(ctx, value):
    """Follow only a reflection's name and plain aliases, never computed names."""
    found_name = False
    while value is not None:
        item = ctx.nodes[value]
        if item["kind"] == "reflection" and found_name:
            return item["label"]
        if len(item["parents"]) != 1:
            break
        if item["kind"] == "attribute" and item["label"] == "name" and not found_name:
            found_name = True
        elif item["kind"] not in ("argument", "binding", "return"):
            break
        value = item["parents"][0]
    return None
