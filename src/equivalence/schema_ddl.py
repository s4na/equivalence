"""Read the generated SQLite script as data. Never open a database."""

import math
import re
from collections.abc import Iterator
from decimal import Decimal, InvalidOperation

from .model import Unsupported, require
from .schema_shape import Column, Shape

GUARD = """PRAGMA foreign_keys = ON;
BEGIN IMMEDIATE;
CREATE TEMP TABLE "_shifter_init" (ready INTEGER NOT NULL CHECK (ready = 1));
INSERT OR ROLLBACK INTO temp."_shifter_init"
  SELECT (SELECT foreign_keys FROM pragma_foreign_keys) AND NOT EXISTS (SELECT 1 FROM main.sqlite_schema);
"""
_END = "\nCOMMIT;\n"

_NAME = r'"((?!sqlite_)[a-z][a-z0-9_]*)"'
_OBJECT = r'"((?!sqlite_)[a-z][a-z0-9_]{0,63})"'
_TABLE = re.compile(rf"CREATE TABLE {_OBJECT} \(")
_INDEX = re.compile(rf"CREATE (UNIQUE )?INDEX {_OBJECT} ON {_OBJECT} \((.+)\);")
_VIRTUAL = re.compile(
    rf"CREATE VIRTUAL TABLE {_OBJECT} USING fts5\((.+?)(, tokenize='porter')?\);"
)
_PRIMARY = '"id" INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL'
_COLUMN = re.compile(
    rf"{_NAME} ((VARCHAR|TEXT|INTEGER|BIGINT|BOOLEAN|FLOAT|BLOB|DATETIME|DATE|TIME|JSON)"
    r"(?:\((0|[1-9][0-9]{0,9})\))?)"
)
_ACTION = r"(CASCADE|SET NULL|RESTRICT)"
_KEY = re.compile(
    rf'CONSTRAINT {_NAME} FOREIGN KEY \({_NAME}\) REFERENCES {_OBJECT} \("id"\)'
    rf"(?: ON DELETE {_ACTION})?(?: ON UPDATE {_ACTION})?"
)


def _literal(kind: str, size: int | None, value: str) -> bool:
    if value == "NULL":
        return True
    if kind in ("TEXT", "VARCHAR"):
        return bool(re.fullmatch(r"'(?:[^']|'')*+'", value))
    if kind == "BOOLEAN":
        return value in ("TRUE", "FALSE")
    if kind == "FLOAT" and re.fullmatch(
        r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+(?:e[+-][0-9]+)?|e[+-][0-9]+)", value
    ):
        return math.isfinite(float(value))
    if kind in ("INTEGER", "BIGINT", "FLOAT") and re.fullmatch(
        r"0|-?[1-9][0-9]{0,18}", value
    ):
        bound = 1 << (8 * min(size or 8, 8) - 1)
        return -bound <= int(value) < bound
    return False


def _column(row: str) -> Column:
    # A quoted default always ends with a quote, even if its text contains SQL.
    not_null = row.endswith(" NOT NULL")
    declaration, has_default, value = row.removesuffix(" NOT NULL").partition(
        " DEFAULT "
    )
    match = _COLUMN.fullmatch(declaration)
    require(match, "unsupported column declaration")
    field, sql_type, kind, limit = match.groups()
    require(field != "id", "unexpected id column")
    size = int(limit) if limit else None
    if size is not None:
        require(
            (kind == "DATETIME" and size <= 6)
            or (kind in ("INTEGER", "VARCHAR") and 1 <= size < 2**31),
            "unsupported column size",
        )
    if has_default:
        require(_literal(kind, size, value), "unsupported column default")
        # Ruby can print an exponent where Python uses a decimal point.
        # Leave integer defaults exact, including those beyond float precision.
        if kind == "FLOAT" and ("." in value or "e" in value):
            rendered = repr(float(value))
            try:
                require(Decimal(value) == Decimal(rendered), "imprecise float default")
            except InvalidOperation:
                raise Unsupported("unsupported float default") from None
            value = rendered
    return field, sql_type, not_null, value if has_default else None, False


def _table(shape: Shape, table: str, lines: Iterator[str]) -> None:
    require(not shape.virtual and not shape.indexes, "unexpected table order")
    require(table not in shape.tables, "duplicate table")
    columns = shape.tables[table] = []
    constraints = False
    for line in lines:
        require(line.startswith("  "), "missing table member")
        row = line[2:].removesuffix(",")
        if key := _KEY.fullmatch(row):
            constraints = True
            name, field, target, delete, update = key.groups("")
            require((table, name) not in shape.keys, "duplicate foreign key")
            shape.keys[table, name] = field, target, delete, update
        else:
            require(not constraints, "unexpected column after foreign key")
            if row == _PRIMARY:
                require(not columns, "unexpected primary key")
                columns.append(("id", "INTEGER", True, None, True))
            else:
                columns.append(_column(row))
        if not line.endswith(","):
            require(next(lines, None) == ");", "missing table terminator")
            return
    raise Unsupported("incomplete table declaration")


def _fields(names: str) -> tuple[str, ...]:
    fields = []
    for token in names.split(", "):
        match = re.fullmatch(_NAME, token)
        require(match, "unsupported column reference")
        fields.append(match[1])
    return tuple(fields)


def read_ddl(source: str) -> Shape:
    """Accept only the guarded, complete script in the generator's line format."""
    require(
        source.startswith(GUARD) and source.endswith(_END),
        "missing schema guard or commit",
    )
    require("\x00" not in source and "\r" not in source, "invalid schema text")
    shape = Shape()
    # Split on LF alone. Other Unicode line separators can occur in defaults.
    lines = iter(source[len(GUARD) : -len(_END)].split("\n"))
    for line in lines:
        if table := _TABLE.fullmatch(line):
            _table(shape, table[1], lines)
        elif virtual := _VIRTUAL.fullmatch(line):
            name, fields, porter = virtual.groups()
            require(not shape.indexes, "unexpected virtual table order")
            require(name not in shape.virtual, "duplicate virtual table")
            shape.virtual[name] = _fields(fields), bool(porter)
        elif index := _INDEX.fullmatch(line):
            unique, name, target, fields = index.groups()
            require(name not in shape.indexes, "duplicate index")
            shape.indexes[name] = target, _fields(fields), bool(unique)
        else:
            raise Unsupported("unsupported schema statement")
    shape.validate()
    return shape
