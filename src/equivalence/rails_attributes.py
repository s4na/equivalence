"""Resolve a Rails property through its association or the latest column value."""

from .discovery import children, field
from .rails_builders import projected
from .rails_names import classify, singularize

_READER_SUFFIXES = ("_before_type_cast", "_for_database", "_came_from_user?")


def read_property(ctx, source, key, node, through):
    owner = ctx.types.get(source)
    info = ctx.index.model(owner) if owner else None
    record = ctx.origins.get(source, source)
    if (
        info
        and info.record
        and key
        in (
            "attributes",
            "attributes_before_type_cast",
            "attributes_for_database",
            "as_json",
            "serializable_hash",
            "to_json",
            "to_hash",
            "to_h",
        )
    ):
        ctx.gap("implicit serialization fields", node)
        writes = [
            value for (origin, _), value in ctx.writes.items() if origin == record
        ]
        return ctx.emit("unknown", key, node, [source, *writes])
    if info and key in info.unresolved_associations:
        ctx.gap("unresolved association target: " + key, node)
        keys = info.unresolved_associations[key]
        writes = [
            ctx.writes.get((record, ctx.column_name(info, column, node)))
            for column in keys
            if column
        ]
        selection = ctx.created.get(record, source)
        return ctx.emit("association", key, node, [selection, *writes])
    target = info.associations.get(key) if info else None
    if target:
        return _association(ctx, info, source, record, key, target, node, through)
    # Rails context objects often expose an accessor with the same
    # underscored name as a model. Record that assumption explicitly.
    if ctx.nodes[source]["kind"] == "constant" and key.isidentifier():
        candidate = classify(key)
        if ctx.index.model(candidate):
            result = ctx.emit("inferred receiver", key, node, [source])
            ctx.types[result] = candidate
            ctx.gap("model inferred from an accessor name", node)
            return result
    return _column(ctx, info, source, record, key, node)


def _association(ctx, info, source, record, key, target, node, through):
    ctx.check_callbacks(target, "find")
    attribute = info.association_keys[key]
    if not attribute:
        ctx.gap("unresolved association key", node)
    column = ctx.column_name(info, attribute, node)
    parent = ctx.writes.get((record, column))
    if parent is None and ctx.initializers:
        alternatives = [key]
        if key in info.collections:
            alternatives.append(singularize(key) + "_ids")
        parent = projected(ctx, source, column, node, alternatives)
    if parent is None:
        parent = source
        if record in ctx.created:
            parent = ctx.written_attribute(
                column, node, record, ctx.created[record], None
            )
    if key in info.through:
        # The intermediate relation can have an owner-dependent
        # scope. Its presence does not resolve the final SQL join.
        ctx.gap("unresolved through association join", node)
        via = info.through[key]
        if (
            via in info.associations
            and via not in (*through, key)
            and len(through) < 12
        ):
            parent = ctx.property(source, via, node, (*through, key))
            # A join's source reflection can name a different class
            # from the public association. Keep the SQL gap above.
            if key in info.through_sources:
                join = ctx.index.model(info.associations[via])
                if join:
                    sources = set(info.through_sources[key]).intersection(
                        join.associations
                    )
                    if len(sources) == 1:
                        target = join.associations[sources.pop()]
    changes = ctx.collection_changes(source, key)
    result = ctx.emit("association", key, node, [parent, changes])
    ctx.types[result] = target
    scope = info.association_scopes.get(key)
    if scope is not None:
        params = children(field(scope, "parameters"))
        if scope.type != "lambda" or len(params) > 1:
            ctx.gap("unresolved association scope", scope)
            return result
        # Rails evaluates the lambda on the target relation and
        # supplies the owner as its optional first argument.
        body = ctx.invoke(key, scope, {}, params, [source] if params else [], result)
        if ctx.types.get(body) != target:
            ctx.gap("unresolved association scope result", scope)
        result = ctx.emit("scope", key, node, [result, body])
        ctx.types[result] = target
    if key in info.collections:
        ctx.collections[result] = (source, key)
        ctx.many.add(result)
    if key in info.belongs_to and parent in ctx.assigned_objects:
        ctx.related_records[result] = ctx.assigned_objects[parent]
    return result


def reader_column(key, enums):
    """Return the backing column and the assumption needed for a generated reader."""
    for suffix in _READER_SUFFIXES:
        if key.endswith(suffix):
            column = key.removesuffix(suffix)
            return column, "assumed generated attribute reader: " + key
    if key.endswith("?"):
        reader = key[:-1]
        column = enums[reader][0] if reader in enums else reader
        return column, "assumed generated attribute predicate: " + key
    return key, None


def _column(ctx, info, source, record, key, node):
    column = key
    if info and info.record:
        column, assumption = reader_column(key, info.enums)
        if assumption:
            ctx.gap(assumption, node)
    column = ctx.column_name(info, column, node)
    selected = ctx.writes.get((record, column))
    if selected is not None:
        return ctx.emit("attribute", key, node, [selected])
    if record in ctx.related_records:
        # A known object may carry its own column writes. Look up
        # only the attribute read, after resolving this assignment.
        related = ctx.related_records[record]
        value = ctx.writes.get((related, column))
        if value is None:
            value = projected(ctx, related, column, node)
        return ctx.emit("attribute", key, node, [source, value])
    if record in ctx.created:
        return ctx.written_attribute(key, node, record, ctx.created[record], None)
    initial = projected(ctx, source, column, node)
    if initial is not None:
        return initial
    return ctx.emit(
        "attribute", key, node, [ctx.fields.get(source, {}).get(key, source)]
    )
