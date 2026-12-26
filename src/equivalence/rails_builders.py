"""Project individual attributes from unsaved Active Record instances."""

from .discovery import field
from .rails_params import name_of


def arguments(ctx, args, values):
    """Expand a known attribute hash without treating a scalar as a column."""
    attributes = {}
    for i, (arg, value) in enumerate(zip(args, values, strict=True)):
        if value in ctx.fields and arg.type != "pair":
            attributes.update(ctx.fields[value])
        else:
            name = name_of(field(arg, "key")) or str(i)
            attributes[name] = value
    return attributes


def build_record(ctx, info, method, node, receiver, args, values):
    attributes = arguments(ctx, args, values)
    record = ctx.emit("record", method, node, [receiver, *values])
    ctx.types[record] = ctx.types[receiver]
    if ctx.nodes[ctx.origins.get(receiver, receiver)]["kind"] != "constant":
        ctx.gap("unresolved constructor defaults from relation", node)
    if any(k.isdigit() for k in attributes):
        ctx.gap("dynamic record attributes", node)
        return record
    if "initialize" in info.methods:
        ctx.gap("custom record initializer", node)
    columns = {}
    for key, value in attributes.items():
        column, value = ctx.pending_column(info, key, value, node)
        setter = info.methods.get(key + "=") or info.methods.get(column + "=")
        if setter:
            ctx.gap("untraced custom attribute setter", setter)
        columns[column] = value
    ctx.initializers[record] = columns
    for event, declaration in info.model_callbacks:
        if event in ("initialize", "*"):
            ctx.gap("untraced initialization callback", declaration)
    return record


def _store_member(ctx, value, member, node):
    """Read only the requested key, retaining an opaque hash as uncertain evidence."""
    fields = ctx.fields.get(value)
    if fields is None:
        ctx.gap("unresolved store contents", node)
        return value
    guards = ctx.nodes[value].get("guards", ())
    return ctx.emit("attribute", member, node, [fields.get(member), *guards])


def store_members(ctx, info, record, column, value, node):
    """Keep both views of a store consistent across assignments to the same row."""
    if not info:
        return
    for backing, readers in info.stores.items():
        if column == backing:
            for reader, member in readers.items():
                yield reader, _store_member(ctx, value, member, node)
        elif column in readers:
            previous = ctx.writes.get((record, backing))
            if previous is None:
                previous = ctx.initializers.get(record, {}).get(backing)
            if previous is not None and previous not in ctx.fields:
                ctx.gap("partial update of unresolved store", node)
                yield backing, ctx.emit("unknown", backing, node, [previous, value])
                continue
            items = ctx.fields.get(previous, {}).copy()
            if previous is None:
                initial = ctx.initializers.get(record, {})
                items.update(
                    (k, initial[r]) for r, k in readers.items() if r in initial
                )
            items[readers[column]] = value
            yield backing, ctx.mapping("store", node, items)


def projected(ctx, record, column, node, alternatives=()):
    """A lookup selects a row. A constructor supplies individual column values.

    When branches combine both, keep the selection as a control dependency.
    A stored row need not agree with the constructor, so retain a gap too.
    """
    if not ctx.initializers:
        return None
    pending = [record]
    seen = set()
    sources = []
    selectors = []
    guards = []
    built = False
    while pending:
        key = pending.pop()
        if key in seen:
            continue
        seen.add(key)
        entry = ctx.nodes[key]
        guards.extend(entry.get("guards", ()))
        origin = ctx.origins.get(key, key)
        if origin in ctx.initializers:
            built = True
            initial = ctx.initializers[origin]
            sources.extend(initial[k] for k in (column, *alternatives) if k in initial)
            info = ctx.index.model(ctx.types[origin])
            for backing, readers in info.stores.items():
                if column == backing:
                    sources.extend(initial[r] for r in readers if r in initial)
                if column in readers and backing in initial:
                    if column in initial:
                        ctx.gap("overlapping store assignments", node)
                    sources.append(
                        _store_member(ctx, initial[backing], readers[column], node)
                    )
        elif origin in ctx.ambiguous_origins and ctx.nodes[origin]["kind"] in (
            "merge",
            "branch",
            "return",
        ):
            guards.extend(ctx.nodes[origin].get("guards", ()))
            pending.extend(ctx.nodes[origin]["parents"])
        else:
            selectors.append(key)
    if not built:
        return None
    if not sources:
        # An unassigned field may be a generated or inherited reader.
        # Missing evidence cannot establish that it is independent.
        ctx.gap("unresolved constructed attribute: " + column, node)
    if selectors:
        ctx.gap("stored or constructed attribute", node)
        guards.append(ctx.emit("guard", "record lookup", node, selectors))
    result = ctx.emit("attribute", column, node, [*sources, *guards])
    if len(sources) == 1 and not selectors and sources[0] in ctx.assigned_objects:
        ctx.assigned_objects[result] = ctx.assigned_objects[sources[0]]
    return result
