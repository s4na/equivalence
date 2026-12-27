"""Read literal table definitions for plain Rails models and associations."""

import re

from .rails_names import _path, classify
from .rails_params import name_of, options
from .syntax import children, field, text

_SCHEMA = re.compile(r"ActiveRecord::Schema(?:\[\d+\.\d+\])?")
_COLUMN = re.compile(r"[a-z][a-z0-9_]*")
_TYPES = {
    "string",
    "text",
    "integer",
    "bigint",
    "float",
    "decimal",
    "boolean",
    "date",
    "time",
    "datetime",
    "timestamp",
}


def schema_columns(ctx, model, *, association=None):
    """Map candidate names to their source nodes, or return no candidates."""
    table = _path(model) + "s"
    if classify(table) != model:
        return {}
    declaration = None
    if association:
        owner, relation = association
        if relation != table or not _plain_model(ctx, owner, ("has_many", relation)):
            return {}
        declaration = ("belongs_to", _path(owner))
    if not _plain_model(ctx, model, declaration):
        return {}
    schema = ctx.parse("db/schema.rb", optional=True)
    columns = _columns(_table(schema, table))
    if association:
        if not _parent_columns(schema, owner):
            return {}
        foreign = columns.get(_path(owner) + "_id")
        if text(field(foreign, "method")) not in ("integer", "bigint"):
            return {}
    return columns


def _parent_columns(schema, owner):
    """A missing or keyless owner cannot supply the ID used for this list."""
    stem = _path(owner)
    if stem.endswith("lf"):
        table = stem[:-1] + "ves"
    else:
        table = stem + "s"
        if classify(table) != owner:
            return {}
    return _columns(_table(schema, table))


def _plain_model(ctx, model, association):
    if model == "ApplicationRecord" or not re.fullmatch(r"[A-Z][A-Za-z0-9]*", model):
        return False
    parent = _plain_class(ctx, model, association)
    if parent == "ApplicationRecord":
        parent = _plain_class(ctx, parent, None)
    return parent == "ActiveRecord::Base"


def _plain_class(ctx, model, association):
    """Allow only the expected declaration and no class customizations."""
    root = ctx.parse(f"app/models/{_path(model)}.rb", optional=True)
    definitions = children(root)
    if len(definitions) != 1:
        return None
    definition = definitions[0]
    parents = children(field(definition, "superclass"))
    if (
        definition.type != "class"
        or text(field(definition, "name")) != model
        or len(parents) != 1
    ):
        return None
    body = children(field(definition, "body"))
    if model == "ApplicationRecord":
        if len(body) != 1 or text(body[0]) != "primary_abstract_class":
            return None
    elif association:
        if len(body) != 1 or not _association(body[0], *association):
            return None
    elif body:
        return None
    return text(parents[0])


def _association(node, method, relation):
    args = children(field(node, "arguments"))
    return (
        node.type == "call"
        and not field(node, "receiver")
        and not field(node, "block")
        and text(field(node, "method")) == method
        and len(args) == 1
        and args[0].type == "simple_symbol"
        and name_of(args[0]) == relation
    )


def _table(root, table):
    declarations = children(root)
    if len(declarations) != 1:
        return None
    define = declarations[0]
    if (
        define.type != "call"
        or not _SCHEMA.fullmatch(text(field(define, "receiver")))
        or text(field(define, "method")) != "define"
    ):
        return None
    match = None
    for call in children(field(field(define, "block"), "body")):
        if call.type != "call" or field(call, "receiver"):
            return None
        method = text(field(call, "method"))
        if method in ("add_foreign_key", "enable_extension") and not field(
            call, "block"
        ):
            continue
        args = children(field(call, "arguments"))
        if method != "create_table" or not args or not name_of(args[0]):
            return None
        if name_of(args[0]) != table:
            continue
        opts = options(args[1:])
        if (
            match is not None
            or len(opts) != len(args) - 1
            or opts.keys() - {"force", "charset", "collation"}
            or not field(call, "block")
        ):
            return None
        match = call
    return match


def _columns(table):
    block = field(table, "block")
    params = children(field(block, "parameters"))
    if len(params) != 1 or params[0].type != "identifier":
        return {}
    columns = {"id": table}
    for call in children(field(block, "body")):
        if (
            call.type != "call"
            or text(field(call, "receiver")) != text(params[0])
            or field(call, "block")
        ):
            return {}
        method = text(field(call, "method"))
        args = children(field(call, "arguments"))
        if method == "index":
            continue
        if method == "timestamps":
            names = ("created_at", "updated_at")
        elif method in _TYPES and args:
            names = (name_of(args.pop(0)),)
        else:
            return {}
        if any(arg.type != "pair" for arg in args):
            return {}
        for name in names:
            if (
                not name
                or not _COLUMN.fullmatch(name)
                or name == "type"
                or name in columns
            ):
                return {}
            columns[name] = call
    return columns
