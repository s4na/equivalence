"""Read column declarations for an empty, conventionally named Rails model."""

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


def schema_columns(ctx, value):
    """Only consider direct model queries with no intervening projection."""
    if value in ctx.ambiguous_origins or value in ctx.elements or value in ctx.fields:
        return {}
    origin = ctx.origins.get(value, value)
    query = next((q for q in ctx.queries if q["node"] == origin), None)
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
    return _declarations(ctx, query["model"])


def _declarations(ctx, model):
    """Map candidate names to their source nodes, or return no candidates."""
    if not re.fullmatch(r"[A-Z][A-Za-z0-9]*", model):
        return {}
    table = _path(model) + "s"
    if classify(table) != model or model == "ApplicationRecord":
        return {}
    parent = _plain_class(ctx, model, [])
    if parent == "ApplicationRecord":
        parent = _plain_class(ctx, parent, ["primary_abstract_class"])
    if parent != "ActiveRecord::Base":
        return {}
    schema = ctx.parse("db/schema.rb", optional=True)
    return _columns(_table(schema, table))


def _plain_class(ctx, model, statements):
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
        or [text(stmt) for stmt in children(field(definition, "body"))] != statements
    ):
        return None
    return text(parents[0])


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
