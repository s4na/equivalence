"""Observe persisted rows through an independent reader of a small test database."""

import hashlib
import json
import re
import subprocess
from binascii import unhexlify

from .observation_json import observation_key

# PRIMARY in KEY_COLUMN_USAGE distinguishes a real primary key from a unique
# index that the server may report as PRI in COLUMNS.COLUMN_KEY.
_METADATA = """
SELECT t.TABLE_NAME, t.ENGINE, c.COLUMN_NAME, c.DATA_TYPE, c.ORDINAL_POSITION,
       COALESCE(k.ORDINAL_POSITION, 0), COUNT(*) OVER (), HEX(t.TABLE_SCHEMA)
FROM information_schema.TABLES t
LEFT JOIN information_schema.COLUMNS c
  ON c.TABLE_SCHEMA = t.TABLE_SCHEMA AND c.TABLE_NAME = t.TABLE_NAME
LEFT JOIN information_schema.KEY_COLUMN_USAGE k
  ON k.TABLE_SCHEMA = c.TABLE_SCHEMA AND k.TABLE_NAME = c.TABLE_NAME
  AND k.COLUMN_NAME = c.COLUMN_NAME AND k.CONSTRAINT_NAME = 'PRIMARY'
WHERE t.TABLE_SCHEMA = DATABASE() AND t.TABLE_TYPE = 'BASE TABLE'
ORDER BY t.TABLE_NAME, c.ORDINAL_POSITION;
"""
_INTEGERS = {"tinyint", "smallint", "mediumint", "int", "bigint"}
_TEXT = {"char", "varchar", "tinytext", "text", "mediumtext", "longtext", "enum", "set"}
_MAX_ROWS = 10000


def _schema(metadata):
    if not metadata:
        raise ValueError("no visible base tables")
    columns, keys = {}, {}
    for table, engine, name, kind, position, key, size, _ in metadata:
        if size != str(len(metadata)) or engine != "InnoDB":
            raise ValueError("incomplete metadata or non-InnoDB table")
        if not all(re.fullmatch(r"[a-zA-Z0-9_]+", v) for v in (table, name)):
            raise ValueError("unsupported table or column name")
        fields = columns.setdefault(table, {})
        if name in fields or int(position) != len(fields) + 1:
            raise ValueError("incomplete column list")
        fields[name] = kind
        if key != "0":
            pk = keys.setdefault(table, {})
            if int(key) in pk:
                raise ValueError("duplicate primary key position")
            pk[int(key)] = name
    for table, fields in columns.items():
        pk = keys.get(table, {})
        if not pk or sorted(pk) != list(range(1, len(pk) + 1)):
            raise ValueError("every table needs a complete primary key")
        yield table, fields, [pk[i] for i in sorted(pk)]


def _value(kind, encoded):
    if encoded == "N":
        return None
    if not encoded.startswith("V"):
        raise ValueError("invalid snapshot cell")
    data = unhexlify(encoded[1:])
    if kind in _INTEGERS:
        return int(data)
    if kind in _TEXT:
        return data.decode("utf-8")
    # Keep exact byte sequences for binary data and avoid rounding decimals.
    return {"type": kind, "hex": data.hex()}


def _select(table, fields):
    # A non-null prefix preserves empty/final fields in tab-delimited output.
    # Casting before HEX avoids numeric conversion of integers and decimals.
    cells = []
    for name, kind in fields.items():
        expr = f"`{name}`"
        if kind in _TEXT:
            expr = f"CONVERT({expr} USING utf8mb4)"
        cells.append(
            f"IF(`{name}` IS NULL, 'N', CONCAT('V', HEX(CAST({expr} AS BINARY))))"
        )
    return (
        f"SELECT 'rows', COUNT(*) FROM `{table}`;\n"
        f"SELECT {', '.join(cells)} FROM `{table}` LIMIT {_MAX_ROWS};"
    )


class MySQLSnapshot:
    """Read one MySQL 8 schema using an isolated, full-SELECT connection.

    query(sql) must run all statements in a fresh session on the same database
    and return all result sets in order as rows of strings, without headers.
    Use a dedicated fixture database with no concurrent writers or DDL.
    """

    def __init__(self, query):
        self.query = query
        self.metadata = list(query(_METADATA))
        self.tables = list(_schema(self.metadata))
        self._reads = "\n".join(
            [
                _METADATA,
                *(_select(table, fields) for table, fields, _ in self.tables),
                "COMMIT;",
                "SELECT 'end';",
            ]
        )

        self.sql = (
            "SET SESSION time_zone = '+00:00';\n"
            "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ;\n"
            "START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY;\n" + self._reads
        )

    def __call__(self, *, read_uncommitted=False):
        sql = self.sql
        if read_uncommitted:
            # Only for witnessing a parked writer before fault injection.
            # Never use this view to credit a committed change.
            sql = (
                "SET SESSION time_zone = '+00:00';\n"
                "SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED;\n"
                "START TRANSACTION READ ONLY;\n" + self._reads
            )
        records = iter(self.query(sql))
        if any(next(records, None) != expected for expected in self.metadata):
            raise ValueError("schema changed or incomplete metadata")
        snapshot = {}
        for table, fields, primary in self.tables:
            marker, size = next(records, ())
            if marker != "rows" or not size.isdecimal() or int(size) > _MAX_ROWS:
                raise ValueError("incomplete or oversized table")
            rows = {}
            for _ in range(int(size)):
                row = {
                    name: _value(kind, value)
                    for (name, kind), value in zip(
                        fields.items(), next(records, ()), strict=True
                    )
                }
                key = [row[name] for name in primary]
                index = json.dumps(key, separators=(",", ":"))
                if None in key or index in rows:
                    raise ValueError("missing or duplicate primary key")
                rows[index] = row
            snapshot[table] = dict(sorted(rows.items()))
        if tuple(next(records, ())) != ("end",) or next(records, None) is not None:
            raise ValueError("incomplete snapshot or unexpected data")
        return snapshot


def mysql_reader(command):
    """Create an independent reader using an explicit MySQL CLI command."""

    def query(sql):
        result = subprocess.run(
            command,
            input=sql,
            text=True,
            stdout=subprocess.PIPE,
            check=True,
            timeout=30,
        )
        return [line.split("\t") for line in result.stdout.splitlines()]

    return MySQLSnapshot(query)


def fingerprint(snapshot):
    data = json.dumps(snapshot, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def delta(before, after):
    """Return only changed rows, with null for the missing side of a change."""
    if not before or before.keys() != after.keys():
        raise ValueError("missing or inconsistent snapshot tables")
    result = {}
    for table in sorted(before):
        a, b = before[table], after[table]
        for key in sorted(a.keys() | b.keys()):
            old, new = a.get(key), b.get(key)
            if key in a and key in b and old.keys() != new.keys():
                raise ValueError("inconsistent snapshot columns")
            if observation_key(old) != observation_key(new):
                result.setdefault(table, {})[key] = {"before": old, "after": new}
    return result


def source_changes(before, after):
    """Identify changed columns, or table.* for changes in row membership."""
    sources = set()
    for table, rows in delta(before, after).items():
        for change in rows.values():
            old, new = change["before"], change["after"]
            if old is None or new is None:
                sources.add(f"{table}.*")
            else:
                for name in old:
                    if observation_key(old[name]) != observation_key(new[name]):
                        sources.add(f"{table}.{name}")
    return sorted(sources)
