"""Track materialized collections, association proxies and literal arrays."""

import re

from .discovery import children, field, text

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
            current = iteration_source(ctx, source, node)
            return ctx.emit("transform", name, node, [current])
    if (
        source in ctx.many
        and name in ("to_a", "to_ary", "records")
        and not args
        and not call.block
    ):
        relation = iteration_source(ctx, source, node)
        result = ctx.emit("transform", name, node, [relation])
        ctx.elements[result] = (collection_item(ctx, relation, node),)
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


def iteration_source(ctx, source, node):
    """Resolve a retained relation when it is consumed, before the block runs."""
    origin = ctx.origins.get(source, source)
    if origin in ctx.collections:
        return ctx.refresh_collection(source, origin, node)
    return source


def collection_item(ctx, value, node):
    if value in ctx.many:
        item = ctx.emit("binding", "element", node, [value])
        ctx.many.discard(item)
        return item
    if value not in ctx.elements:
        return value
    guards = ctx.nodes[value].get("guards", ())
    return ctx.emit("binding", "element", node, [*ctx.elements[value], *guards])


def block_call(ctx, env, call):
    """Bind element parameters and project the result of a collection block."""
    node, name, source, _, values = call
    block = call.block
    if source in ctx.fields and name != "tap":
        # A hash yields pairs, not records. Unknown destructuring must
        # not expand the whole hash under every block parameter.
        ctx.gap("unsupported hash block: " + name, block)
        return ctx.emit("unknown", name, node, [source, *values])
    local = env.copy()
    params = children(field(block, "parameters"))
    if name != "tap" and source in ctx.elements and not ctx.elements[source]:
        if name in ("inject", "reduce"):
            return values[0] if values else ctx.emit("literal", "nil", node)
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
            source = iteration_source(ctx, source, block)
        for i, param in enumerate(params):
            parent = (
                values[0]
                if i == 0 and name in ("inject", "reduce") and values
                else source
                if name == "tap"
                else collection_item(ctx, source, param)
            )
            local[text(param)] = ctx.emit("binding", text(param), param, [parent])
    else:
        ctx.gap("block result assumed: " + name, node)
    completed, value = ctx.evaluate_block(block, env, local, source, tap=name == "tap")
    if not completed or name == "tap":
        return source
    if name in ("sort_by", "reject", "select", "filter"):
        # These blocks select or order existing rows. Their return value
        # controls membership or position, not the attributes of each row.
        guard = ctx.emit("guard", name, block, [value])
        result = ctx.emit("wrapper", name, node, [source, guard])
        # Enumerable returns an array here. A later iteration over this
        # snapshot must not pick up writes to the original association.
        if ctx.origins.get(result) in ctx.collections:
            ctx.origins.pop(result)
        return result
    if name == "each":
        return source
    if name in ("map", "collect"):
        guard = ctx.collection_guard(source, block)
        return ctx.emit("wrapper", name, node, [value, guard])
    if name == "group_by":
        ctx.gap("dynamic grouped JSON keys", block)
        guard = ctx.emit("guard", name, block, [value])
        return ctx.emit("transform", name, node, [source, guard])
    if name in ("inject", "reduce"):
        # With no block invocation Ruby returns the seed, or the sole
        # element for an unseeded reduction of a one-element collection.
        initial = values[0] if values else collection_item(ctx, source, node)
        guard = ctx.emit("guard", name, block, [source])
        return ctx.emit("wrapper", name, node, [initial, value, guard])
    return ctx.emit("wrapper", name, node, [value])
