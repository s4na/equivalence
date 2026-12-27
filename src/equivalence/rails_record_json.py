"""Select implicit record fields and their latest writes by the same rules."""

from dataclasses import dataclass

from .rails_names import literal_names
from .rails_schema import schema_columns
from .syntax import text


@dataclass(frozen=True)
class ColumnFilter:
    operation: str
    names: frozenset[str]

    def includes(self, column):
        if self.operation == "only":
            return column in self.names
        return column not in self.names


NO_COLUMNS = ColumnFilter("only", frozenset())


def json_columns(args, opts):
    """Active Model applies only before except. A dynamic filter may omit any column."""
    if (
        len(opts) != len(args)
        or None in opts
        or {"serializer", "each_serializer"} & opts.keys()
    ):
        return NO_COLUMNS
    for key in ("only", "except"):
        if key not in opts or text(opts[key]) in ("nil", "false"):
            continue
        names = literal_names(opts[key])
        if opts[key] is None or not all(names):
            return NO_COLUMNS
        return ColumnFilter(key, frozenset(names))
    return None


def projected_fields(ctx, value, selection):
    """Skip hidden fields before reading individual record attributes."""
    if selection == NO_COLUMNS:
        return {}
    columns = _record_columns(ctx, value)
    if selection is None:
        return columns
    return {key: node for key, node in columns.items() if selection.includes(key)}


def _record_columns(ctx, value):
    if value in ctx.ambiguous_origins or value in ctx.elements or value in ctx.fields:
        return {}
    origin = ctx.origins.get(value, value)
    queries = {q["node"]: q for q in ctx.queries}
    if origin in ctx.collections and value in ctx.many:
        return _collection_columns(ctx, origin, queries)
    query = queries.get(origin)
    if not query or ctx.nodes[query["receiver"]]["kind"] != "constant":
        return {}
    method = query["operation"]
    if method == "create!":
        if any(key.isdigit() for key in query["arguments"]):
            return {}
    elif method != "all" and (
        method not in ("find", "find_by", "find_by!", "order", "where")
        or not query["arguments"]
    ):
        # An argumentless where returns a WhereChain.
        return {}
    return schema_columns(ctx, query["model"])


def _collection_columns(ctx, origin, queries):
    """Walk receivers back to the owner without crossing a projection or scope."""
    owner, name = ctx.collections[origin]
    parent = queries.get(ctx.origins.get(owner, owner))
    if (
        not parent
        or parent["operation"] not in ("find", "find_by", "find_by!")
        or not parent["arguments"]
        or ctx.nodes[parent["receiver"]]["kind"] != "constant"
        or owner in ctx.many
        or ctx.collection_changes(owner, name) is not None
    ):
        return {}
    while origin in queries:
        query = queries[origin]
        method = query["operation"]
        if method != "all" and (
            method not in ("where", "order", "limit", "offset")
            or not query["arguments"]
        ):
            return {}
        receiver = query["receiver"]
        origin = ctx.origins.get(receiver, receiver)
    link = ctx.nodes[origin]
    if (
        link["kind"] != "association"
        or link["label"] != name
        or link["parents"] != [owner]
    ):
        return {}
    return schema_columns(ctx, ctx.types[origin], association=(parent["model"], name))
