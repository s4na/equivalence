"""Track materialized collections, association proxies and literal arrays."""

import re

from .discovery import text

_COLLECTION_READERS = {
    "size",
    "length",
    "empty?",
    "any?",
    "none?",
    "one?",
    "many?",
    "blank?",
    "present?",
}


def collection_call(ctx, env, call):
    """Look up association extensions before model or ordinary collection methods."""
    node, name, source, args, values = call
    origin = ctx.origins.get(source, source)
    if origin in ctx.collections:
        owner, relation = ctx.collections[origin]
        owner_info = ctx.index.model(ctx.types[owner])
        extension = owner_info.extensions[relation].get(name)
        if extension is not None:
            return ctx.invoke(name, extension, env, args, values, source)
        if name == "proxy_association" and not args:
            return ctx.emit("proxy", name, node, [origin])
        if not args and not call.block and name in _COLLECTION_READERS:
            # These consumers can use an already loaded association.
            # Reflect candidate changes without inventing a SQL call.
            current = ctx.iteration_source(source, node)
            return ctx.emit("transform", name, node, [current])
    if (
        source in ctx.many
        and name in ("to_a", "to_ary", "records")
        and not args
        and not call.block
    ):
        relation = ctx.iteration_source(source, node)
        result = ctx.emit("transform", name, node, [relation])
        ctx.elements[result] = (ctx.collection_item(relation, node),)
        return result
    if source is not None and ctx.nodes[source]["kind"] == "proxy" and name == "owner":
        proxy = ctx.nodes[source]["parents"][0]
        owner, _ = ctx.collections[proxy]
        value = ctx.emit("return", name, node, [owner])
        ctx.owner_references[value] = proxy
        return value
    return NotImplemented


def array_call(ctx, call):
    node, name, source, args, values = call
    if source in ctx.elements and name in ("push", "append", "<<"):
        return append_items(ctx, node, source, values)
    if source in ctx.elements and name == "sort" and not args and not call.block:
        result = ctx.emit("wrapper", name, node, [source])
        ctx.elements[result] = tuple(ctx.elements[source])
        return result
    if source in ctx.elements and name in (
        "[]",
        "fetch",
        "at",
        "dig",
        "first",
        "last",
    ):
        return _array_lookup(ctx, source, node, name, args, values)
    return NotImplemented


def unresolved_container(ctx, call):
    node, name, source, args, values = call
    # Calls on containers may mutate every alias. Only replay a
    # definite clear of a literal container, never a conditional one.
    ctx.gap("unresolved container operation: " + name, node)
    if name == "clear" and not args and not ctx.guards:
        items = ctx.fields.get(source, ctx.elements.get(source))
        if isinstance(items, (dict, list)):
            items.clear()
            ctx.literal_keys.get(source, {}).clear()
            return source
    return ctx.emit("unknown", name, node, [source, *values])


def append_items(ctx, node, source, items):
    # Keep candidate JSON fields on aliases of the same literal array.
    # General mutations can depend on control flow and are not replayed.
    ctx.gap("mutable array contents are approximate", node)
    array = ctx.elements[source]
    if isinstance(array, list) and not ctx.guards:
        for item in items:
            if ctx.elements.get(item) is not array:
                array.append(item)
    return source


def _array_lookup(ctx, source, node, name, args, values):
    items = ctx.elements[source]
    guards = ctx.nodes[source].get("guards", ())
    token = text(args[0]) if len(args) == 1 else ""
    if name in ("first", "last") and not args:
        token = "0" if name == "first" else "-1"
    if (
        isinstance(items, list)
        and not guards
        and re.fullmatch(r"-?(0|[1-9][0-9]{0,15})", token)
    ):
        index = int(token)
        if -len(items) <= index < len(items):
            return ctx.emit("return", name, node, [items[index]])
        if name != "fetch":
            return ctx.emit("literal", "nil", node)
    ctx.gap("unresolved collection index", node)
    return ctx.emit("unknown", name, node, [source, *values])
