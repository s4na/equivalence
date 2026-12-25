"""Perturb explicitly selected cells of a disposable MySQL fixture clone."""

import re
from dataclasses import replace
from itertools import islice, zip_longest

from .model import require

_NUMERIC = {"tinyint", "smallint", "mediumint", "int", "bigint"}
_TEXT = {"char", "varchar", "tinytext", "text", "mediumtext", "longtext"}


def _schema_name(reader):
    # MySQLSnapshot includes HEX(TABLE_SCHEMA) on every metadata row.
    names = {row[-1] for row in reader.metadata}
    require(len(names) == 1, "expected a single fixture database")
    name = names.pop()
    require(re.fullmatch(r"(?:[0-9A-F]{2})+", name), "invalid database name")
    return name


def _eligible(reader, table, column):
    # Reject keys, computed columns and tables with automatic secondary edits.
    # Identifiers were checked against the snapshot's strict ASCII allowlist.
    rows = reader.query(f"""
SELECT c.COLUMN_NAME FROM information_schema.COLUMNS c
WHERE c.TABLE_SCHEMA = DATABASE() AND c.TABLE_NAME = '{table}'
  AND c.COLUMN_NAME = '{column}' AND c.EXTRA = ''
  AND NOT EXISTS (
    SELECT 1 FROM information_schema.KEY_COLUMN_USAGE k
    WHERE k.TABLE_SCHEMA = c.TABLE_SCHEMA AND k.TABLE_NAME = c.TABLE_NAME
      AND k.COLUMN_NAME = c.COLUMN_NAME
  )
  AND NOT EXISTS (
    SELECT 1 FROM information_schema.COLUMNS t
    WHERE t.TABLE_SCHEMA = c.TABLE_SCHEMA AND t.TABLE_NAME = c.TABLE_NAME
      AND (t.EXTRA LIKE '%on update%' OR t.EXTRA LIKE '% GENERATED%')
  )
  AND NOT EXISTS (
    SELECT 1 FROM information_schema.TRIGGERS s
    WHERE s.EVENT_OBJECT_SCHEMA = c.TABLE_SCHEMA AND s.EVENT_OBJECT_TABLE = c.TABLE_NAME
      AND s.EVENT_MANIPULATION = 'UPDATE'
  );
""")
    return rows == [[column]]


def _targets(initial, reader, columns):
    schema = {name: (fields, key) for name, fields, key in reader.tables}
    targets = []
    for field in sorted(columns):
        table, _, column = field.partition(".")
        require(table in schema, "unknown fixture table")
        fields, key = schema[table]
        kind = fields.get(column)
        require(
            kind in _NUMERIC | _TEXT
            and column not in key
            and all(fields[k] in _NUMERIC | _TEXT for k in key)
            and initial[table]
            and _eligible(reader, table, column),
            "expected a writable non-key integer or text field in a populated table",
        )
        targets.append((table, column, key, kind))
    # Round-robin scheduling gives every requested field a trial even if the
    # first table has more rows than the entire budget.
    for ids in zip_longest(*(sorted(initial[t]) for t, *_ in targets)):
        for target, index in zip(targets, ids, strict=True):
            if index is not None:
                yield *target, index


def _literal(value):
    if value is None:
        return "NULL"
    if type(value) is int:
        return str(value)
    require(isinstance(value, str), "unsupported fixture value")
    return f"CONVERT(X'{value.encode('utf-8').hex()}' USING utf8mb4)"


def _guard(name, value):
    # Compare text byte-for-byte, even with a case-insensitive column collation.
    if isinstance(value, str):
        return f"CAST(CONVERT(`{name}` USING utf8mb4) AS BINARY) <=> X'{value.encode('utf-8').hex()}'"
    return f"`{name}` <=> {_literal(value)}"


def _trial(initial, reader, sample, db, target):
    table, column, key, kind, index = target
    row = initial[table][index]
    old = row[column]
    if kind in _NUMERIC:
        new = 1 if not old else old - (1 if old > 0 else -1)
    else:
        new = "y" if old == "x" else "x"
    updated = {**initial[table], index: {**row, column: new}}
    expected = {**initial, table: updated}
    predicate = " AND ".join(_guard(k, row[k]) for k in key)

    def swap(current, replacement):
        return reader.query(f"""
SET SESSION sql_mode = 'STRICT_ALL_TABLES';
SET autocommit = 1;
UPDATE `{table}` SET `{column}` = {_literal(replacement)}
WHERE HEX(DATABASE()) = '{db}' AND {predicate} AND {_guard(column, current)}
LIMIT 1;
SELECT ROW_COUNT();
""")

    result = None
    try:
        result = swap(old, new)
        require(result == [["1"]] and reader() == expected, "unexpected fixture edit")
        pair = []
        for _ in range(2):
            observation = sample()
            require(
                observation.before == observation.after == expected,
                "fixture changed while measuring a source",
            )
            # Reuse the verified rows. Retaining four complete independent
            # snapshots per trial would scale poorly for multi-table clones.
            pair.append(replace(observation, before=expected, after=expected))
        return tuple(pair)
    finally:
        # The client can lose the acknowledgement of a committed UPDATE.
        # Never overwrite a cell which no longer holds our trial value.
        if result == [["1"]] or (result is None and reader() == expected):
            require(swap(new, old) == [["1"]], "could not restore fixture cell")
        require(reader() == initial, "fixture clone not restored")


def plan_trials(initial, clone_reader, columns, max_trials, *, baseline_reader):
    """Validate both databases and all selected columns before running a driver."""
    require(
        isinstance(columns, (tuple, list))
        and all(isinstance(field, str) for field in columns)
        and type(max_trials) is int
        and 1 <= len(set(columns)) == len(columns) <= max_trials <= 128,
        "use distinct table.column names and budget at least one trial per column (up to 128)",
    )
    db = _schema_name(clone_reader)
    require(
        db != _schema_name(baseline_reader)
        and clone_reader.tables == baseline_reader.tables
        and [row[:-1] for row in clone_reader.metadata]
        == [row[:-1] for row in baseline_reader.metadata]
        and clone_reader() == initial,
        "use a separately named disposable clone with identical schema and rows",
    )
    targets = _targets(initial, clone_reader, columns)
    return db, list(islice(targets, max_trials))


def explore(initial, clone_reader, columns, max_trials, sample, *, baseline_reader):
    """Measure one alternative per cell on a dedicated, trigger-free test clone.

    The caller supplies a read-only GET returning a Sample from the clone
    and a MySQLSnapshot for each database. Grant UPDATE only on the chosen columns.
    """
    db, targets = plan_trials(
        initial, clone_reader, columns, max_trials, baseline_reader=baseline_reader
    )
    return [_trial(initial, clone_reader, sample, db, target) for target in targets]
