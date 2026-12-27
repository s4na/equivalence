"""Extract the declared structure of a literal Rails schema without running Ruby."""

import hashlib
import re

import tree_sitter_ruby
from tree_sitter import Language, Parser

from .model import Unsupported, require
from .schema_inflections import Inflections
from .schema_shape import Shape
from .syntax import children, field, literal, text

_TYPES = {
    "string": "VARCHAR",
    "text": "TEXT",
    "integer": "INTEGER",
    "bigint": "BIGINT",
    "float": "FLOAT",
    "boolean": "BOOLEAN",
    "datetime": "DATETIME",
    "date": "DATE",
    "time": "TIME",
    "binary": "BLOB",
    "json": "JSON",
}
_ACTIONS = {":cascade": "CASCADE", ":restrict": "RESTRICT", ":nullify": "SET NULL"}


def _check(condition):
    require(condition, "unsupported Rails schema declaration")


def _parse(source):
    _check(not re.search(r"[\x00\x04\x1a]", source))
    # A Ruby encoding directive can change the meaning of a quoted literal.
    _check(not re.search(r"(?im)^[ \t]*#.*coding[ \t]*[:=]", source))
    parser = Parser(Language(tree_sitter_ruby.language()))
    try:
        root = parser.parse(source.encode("utf-8")).root_node
    except UnicodeError:
        raise Unsupported("invalid Rails schema encoding") from None
    _check(not root.has_error)
    return children(root)


def _call(call, receiver="", *, block=False):
    _check(
        call.type == "call"
        and text(field(call, "receiver")) == receiver
        and text(field(call, "operator")) == ("." if receiver else "")
        and bool(field(call, "block")) == block
    )
    return text(field(call, "method")), children(field(call, "arguments"))


def _members(call):
    block = field(call, "block")
    param = re.fullmatch(
        r"\|\s*([a-z_][a-z0-9_]*)\s*\|", text(field(block, "parameters"))
    )
    # The Ruby grammar can parse reserved words in the parameter position.
    _check(
        param is not None
        and not re.fullmatch(
            r"_[1-9]|alias|and|begin|break|case|class|def|do|else|elsif|end|ensure|"
            r"false|for|if|in|module|next|nil|not|or|redo|rescue|retry|return|self|"
            r"super|then|true|undef|unless|until|when|while|yield",
            param[1],
        )
    )
    for member in children(field(block, "body")):
        yield _call(member, param[1])


def _options(args, *allowed):
    result = {}
    for option in args:
        key = field(option, "key")
        value = field(option, "value")
        _check(
            option.type == "pair"
            and key is not None
            and key.type in ("hash_key_symbol", "simple_symbol")
            and value is not None
        )
        name = text(key).removeprefix(":")
        _check(name in allowed and name not in result)
        result[name] = value
    return result


def _inflections(source):
    names = Inflections()
    for block in _parse(source):
        method, args = _call(block, "ActiveSupport::Inflector", block=True)
        _check(method == "inflections" and [text(arg) for arg in args] in ([], [":en"]))
        for rule, params in _members(block):
            words = [literal(param) for param in params]
            if rule == "irregular":
                _check(
                    len(words) == 2
                    and all(re.fullmatch("[a-z]{1,64}", word) for word in words)
                )
                names.irregular(*words)
            else:
                _check(
                    rule == "acronym"
                    and len(words) == 1
                    and re.fullmatch("[A-Z][A-Za-z0-9]{0,63}", words[0])
                )
    return names


def _name(node):
    value = text(node)[1:] if node.type == "simple_symbol" else literal(node)
    _check(re.fullmatch("[a-z][a-z0-9_]*", value) and not value.startswith("sqlite_"))
    return value


def _boolean(node, default=False):
    if node is None:
        return default
    _check(node.type in ("true", "false"))
    return node.type == "true"


def _integer(node):
    raw = text(node)
    _check(re.fullmatch("-?(?:0|[1-9](?:_?[0-9]){0,18})", raw))
    value = int(raw)
    _check(-(2**63) <= value < 2**63)
    return value


def _default(kind, node, limit):
    if node is None:
        return None
    if node.type == "nil":
        return "NULL"
    if kind == "boolean":
        return "TRUE" if _boolean(node) else "FALSE"
    if kind in ("string", "text"):
        value = literal(node)
        _check(not re.search(r"[\r\n]", value))
        return "'" + value.replace("'", "''") + "'"
    if kind == "float" and re.fullmatch(r"-?(?:0|[1-9][0-9]*)\.[0-9]+", text(node)):
        value = repr(float(text(node)))
        _check(re.fullmatch(r"-?[0-9]+\.[0-9]+", value))
        return value
    _check(kind in ("integer", "bigint", "float"))
    number = _integer(node)
    if limit:
        _check((number if number >= 0 else ~number).bit_length() < 8 * limit)
    return str(number)


def _column(name, kind, opts, *, nullable=True):
    _check(kind in _TYPES and name != "id")
    size = None
    if "limit" in opts:
        _check(kind in ("integer", "string"))
        size = _integer(opts["limit"])
        _check(1 <= size < 2**31)
    if kind == "datetime":
        precision = opts.get("precision")
        if precision is None:
            size = 6
        elif precision.type != "nil":
            size = _integer(precision)
            _check(0 <= size <= 6)
    else:
        _check("precision" not in opts)
    sql_type = _TYPES[kind] + (f"({size})" if size is not None else "")
    default = _default(kind, opts.get("default"), size)
    return name, sql_type, not _boolean(opts.get("null"), nullable), default, False


def _index(shape, table, fields, opts):
    _check(table in shape.tables and fields)
    if "name" in opts:
        name = _name(opts["name"])
        _check(len(name) <= 64)
    else:
        name = f"index_{table}_on_{'_and_'.join(fields)}"
        _check(len(name) <= 62)
    _check(name not in shape.indexes)
    shape.indexes[name] = (table, fields, _boolean(opts.get("unique")))


def _index_args(shape, table, args):
    _check(args)
    fields = children(args[0]) if args[0].type == "array" else [args[0]]
    _index(
        shape, table, tuple(map(_name, fields)), _options(args[1:], "name", "unique")
    )


def _action(node):
    if node is None:
        return ""
    _check(text(node) in _ACTIONS)
    return _ACTIONS[text(node)]


def _key(shape, table, column, target, opts):
    _check(table in shape.tables)
    if "name" in opts:
        label = _name(opts["name"])
    else:
        digest = hashlib.sha256(f"{table}_{column}_fk".encode()).hexdigest()
        label = "fk_rails_" + digest[:10]
    _check((table, label) not in shape.keys)
    shape.keys[table, label] = (
        column,
        target,
        _action(opts.get("on_delete")),
        _action(opts.get("on_update")),
    )


def _reference(shape, names, table, ref, opts):
    column = f"{ref}_id"
    shape.tables[table].append(_column(column, "integer", opts))
    index = opts.get("index")
    if index is not None and index.type == "hash":
        _index(shape, table, (column,), _options(children(index), "name", "unique"))
    elif _boolean(index, True):
        _index(shape, table, (column,), {})
    if _boolean(opts.get("foreign_key")):
        _key(shape, table, column, names.plural(ref), {})


def _table(shape, names, call, args):
    _check(args)
    table = _name(args[0])
    _check(len(table) <= 64 and table not in shape.tables)
    opts = _options(args[1:], "id", "force")
    if text(opts.get("force")) != ":cascade":
        _boolean(opts.get("force"))
    primary = text(opts.get("id"))
    _check(primary in ("", "false", ":integer", ":bigint"))
    columns = shape.tables[table] = []
    if primary != "false":
        columns.append(("id", "INTEGER", True, None, True))
    for kind, params in _members(call):
        if kind == "timestamps":
            options = _options(params, "null", "precision")
            for stamp in ("created_at", "updated_at"):
                columns.append(_column(stamp, "datetime", options, nullable=False))
        elif kind == "index":
            _index_args(shape, table, params)
        else:
            _check(params)
            name = _name(params[0])
            if kind in ("references", "belongs_to"):
                options = _options(params[1:], "null", "index", "foreign_key")
                _reference(shape, names, table, name, options)
            else:
                options = _options(params[1:], "null", "default", "limit", "precision")
                columns.append(_column(name, kind, options))


def _virtual(shape, args):
    _check(len(args) == 3 and _name(args[1]) == "fts5" and args[2].type == "array")
    table = _name(args[0])
    _check(table not in shape.virtual and len(table) <= 64)
    fields = children(args[2])
    _check(fields)
    porter = fields[-1].type == "string" and literal(fields[-1]) in (
        "tokenize=porter",
        "tokenize='porter'",
        'tokenize="porter"',
    )
    if porter:
        fields.pop()
    shape.virtual[table] = tuple(map(_name, fields)), porter


def _declaration(shape, names, call):
    table_block = text(field(call, "method")) == "create_table"
    method, args = _call(call, block=table_block)
    if table_block:
        _table(shape, names, call, args)
    elif method == "create_virtual_table":
        _virtual(shape, args)
    elif method == "add_index":
        _check(len(args) >= 2)
        _index_args(shape, _name(args[0]), args[1:])
    else:
        _check(method == "add_foreign_key" and len(args) >= 2)
        table, target = map(_name, args[:2])
        opts = _options(
            args[2:], "column", "name", "primary_key", "on_delete", "on_update"
        )
        _check("primary_key" not in opts or _name(opts["primary_key"]) == "id")
        column = (
            _name(opts["column"])
            if "column" in opts
            else names.singular(target) + "_id"
        )
        _key(shape, table, column, target, opts)


def read_schema(source: str, inflections: str = "") -> Shape:
    names = _inflections(inflections)
    nodes = _parse(source)
    _check(len(nodes) == 1)
    root = nodes[0]
    receiver = text(field(root, "receiver"))
    _check(re.fullmatch(r"ActiveRecord::Schema(?:\[8\.[012]\])?", receiver))
    method, args = _call(root, receiver, block=True)
    block = field(root, "block")
    _check(method == "define" and field(block, "parameters") is None)
    opts = _options(args, "version")
    _check("version" not in opts or _integer(opts["version"]) >= 0)
    shape = Shape()
    for step in children(field(block, "body")):
        _declaration(shape, names, step)
    shape.validate()
    return shape
