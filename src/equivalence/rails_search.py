"""Follow search expressions only from a recognized index receiver."""

from .discovery import field
from .rails_params import name_of


def search_operation(ctx, node, method, source, args, values):
    if source is None or source in ctx.types:
        return None
    receiver = ctx.nodes[source]
    if (
        method == "index"
        and receiver["kind"] == "constant"
        and receiver["label"].removeprefix("::") == "ActiveSearch"
    ):
        index = name_of(args[0]) if len(args) == 1 else None
        if not index:
            ctx.gap("dynamic search index", node)
        result = ctx.emit("transform", method, node, [source, *values])
        ctx.search_sources[result] = (index, False)
        return result

    if source not in ctx.search_sources:
        return None
    index, native = ctx.search_sources[source]
    if native:
        # A model reference in a join expression describes the table,
        # not the records selected by the search.
        if method == "model" and not args and index:
            return ctx.emit("attribute", method, node)
        if (
            method == "except"
            and args
            and all(name_of(arg) in ("select", "order") for arg in args)
        ):
            result = ctx.emit("transform", method, node, [source, *values])
            ctx.search_sources[result] = (index, True)
            return result
        return None
    if method not in ("search", "filter", "limit", "to_native_query"):
        return None

    arguments = {}
    for i, (arg, value) in enumerate(zip(args, values, strict=True)):
        if method == "filter" and value in ctx.fields and arg.type != "pair":
            arguments.update(ctx.fields[value])
        else:
            name = name_of(field(arg, "key")) or str(i)
            if method == "filter" and name.isdigit():
                ctx.gap("unresolved search filter", arg)
            arguments[name] = value
    key = ctx.emit("query", method, field(node, "method") or node, [source, *values])
    ctx.queries.append(
        {
            "node": key,
            "model": "ActiveSearch",
            "index": index,
            "operation": method,
            "kind": "search",
            "receiver": source,
            "arguments": {
                name: ctx.argument(value) for name, value in arguments.items()
            },
            "inputs": ctx.inputs(values),
            "receiver_inputs": ctx.inputs([source]),
        }
    )
    ctx.search_sources[key] = (index, method == "to_native_query")
    return key
