"""Track changes to an individual record before and after a Rails write."""

from .rails_builders import store_members

# Branch-local persistence state, separate from staged columns and @associations.
_SAVED = "@@saved"
_DIRECT_WRITES = {"update_column", "update_columns", "update_all"}
_ASSIGNMENTS = {"create", "create!", "update", "update!"} | _DIRECT_WRITES


def prepare_attributes(ctx, info, record, method, node, args, values, predicates):
    """Combine conditional values and staged columns before model callbacks."""
    if (
        method in _ASSIGNMENTS
        and len(values) == 1
        and args[0].type != "pair"
        and values[0] in ctx.alternatives_by_key
    ):
        predicates = {}
        for name, candidate in ctx.alternatives_by_key[values[0]].items():
            column = ctx.column_name(info, name, node)
            previous = ctx.writes.get(
                (record, column), ctx.initializers.get(record, {}).get(column)
            )
            if candidate in ctx.optional_values and previous is not None:
                candidate = ctx.emit("merge", name, node, [previous, candidate])
            predicates[name] = candidate
    first_save = (
        record in ctx.initializers
        and (record, _SAVED) not in ctx.writes
        and (
            (method in ("save", "save!") and not args)
            or method in ("update", "update!")
        )
    )
    if first_save:
        assignments = predicates
        predicates = ctx.initializers[record].copy()
        # A previous valid? can change the attributes that validation
        # sees when Rails runs it again for the insert.
        predicates.update(
            (column, value)
            for (origin, column), value in ctx.writes.items()
            if origin == record and not column.startswith("@")
        )
        # Instance update assigns the new values before calling save.
        for name, value in assignments.items():
            column, value = ctx.pending_column(info, name, value, node)
            predicates[column] = value
    return first_save, predicates


def capture_write(ctx, query, record, selection, node, values, predicates, first_save):
    """Record the effects of a write separately from its selection criteria."""
    key, method, model = query["node"], query["operation"], query["model"]
    ctx.capture_collection_write(record, key, method, model, values, node)
    if record in ctx.initializers and method in (
        "save",
        "save!",
        "update",
        "update!",
    ):
        ctx.writes[record, _SAVED] = key
    if record in ctx.ambiguous_origins:
        ctx.gap("ambiguous record origin for write", node)
    if method == "update_all" or method not in _ASSIGNMENTS:
        # A relation-wide write does not refresh already loaded objects.
        # Preserve possible values on that relation without claiming a reload.
        ctx.gap("unverified record state after " + method, node)
    if method not in _ASSIGNMENTS and not first_save:
        return
    if method in ("create", "create!"):
        record = key
        ctx.created[key] = selection
    if not predicates or any(k.isdigit() for k in predicates):
        ctx.gap("unresolved attribute write", node)
        return
    info = ctx.index.model(model)
    for name, value in predicates.items():
        # A constructor already projected an assigned object to
        # its foreign key. Keep the object for subsequent reads.
        related = ctx.assigned_objects.get(value) if first_save else None
        column = ctx.column_name(info, name, node)
        if info and method not in _DIRECT_WRITES:
            setter = info.methods.get(name + "=") or info.methods.get(column + "=")
            if setter:
                ctx.gap("untraced custom attribute setter", setter)
            elif column in info.belongs_to:
                column, value, related = ctx.assigned_key(info, column, value, node)
        attribute = ctx.written_attribute(column, node, key, selection, value)
        ctx.writes[record, column] = attribute
        if info and column in info.stores and value in ctx.fields:
            ctx.fields[attribute] = ctx.fields[value]
        for reader, member in store_members(ctx, info, record, column, value, node):
            derived = ctx.written_attribute(reader, node, key, selection, member)
            ctx.writes[record, reader] = derived
            if member in ctx.fields:
                ctx.fields[derived] = ctx.fields[member]
        if related is not None:
            ctx.assigned_objects[attribute] = related
            if related in ctx.initializers and (related, _SAVED) not in ctx.writes:
                ctx.gap("unverified autosave of associated record", node)
