"""Structural facts shared by the two independent, static schema readers."""

from dataclasses import dataclass, field

from .model import require

# Declared SQL type, nullability and defaults matter even for an empty table.
Column = tuple[str, str, bool, str | None, bool]
Index = tuple[str, tuple[str, ...], bool]
ForeignKey = tuple[str, str, str, str]
VirtualTable = tuple[tuple[str, ...], bool]


@dataclass
class Shape:
    tables: dict[str, list[Column]] = field(default_factory=dict)
    indexes: dict[str, Index] = field(default_factory=dict)
    keys: dict[tuple[str, str], ForeignKey] = field(default_factory=dict)
    virtual: dict[str, VirtualTable] = field(default_factory=dict)

    def validate(self) -> None:
        require(self.tables or self.virtual, "empty schema")
        names = set(self.tables)
        fields = {}
        for table, columns in self.tables.items():
            require(columns, "empty table")
            primary = columns[0][4]
            require(len(columns) - int(primary) < 2000, "too many columns")
            fields[table] = {col[0]: col[1].partition("(")[0] for col in columns}
            require(len(fields[table]) == len(columns), "duplicate column")
            for i, (field_name, _, _, _, key) in enumerate(columns):
                require(
                    (field_name == "id") == key and (not key or i == 0),
                    "invalid primary key",
                )
        for (table, _), (column, target, _, _) in self.keys.items():
            require(
                fields.get(table, {}).get(column) in ("INTEGER", "BIGINT")
                and "id" in fields.get(target, {}),
                "invalid foreign key",
            )
        for table, (columns, porter) in self.virtual.items():
            require(
                table not in ("rank", "rowid")
                and columns
                and len(columns) + int(porter) <= 1994
                and len(columns) == len(set(columns))
                and all(
                    len(c) <= 64 and c not in (table, "rank", "rowid", "id")
                    for c in columns
                ),
                "invalid virtual table",
            )
            for suffix in ("", "_data", "_idx", "_content", "_docsize", "_config"):
                require(table + suffix not in names, "schema name collision")
                names.add(table + suffix)
        for name, (table, columns, _) in self.indexes.items():
            require(name not in names, "schema name collision")
            require(
                columns
                and len(columns) == len(set(columns))
                and set(columns) <= fields.get(table, {}).keys(),
                "invalid index columns",
            )

    def _objects(self) -> dict[str, dict]:
        return {
            "tables": dict.fromkeys(self.tables, True),
            "columns": {
                (table, col[0]): (i, col[1:])
                for table, columns in self.tables.items()
                for i, col in enumerate(columns)
            },
            "indexes": self.indexes,
            "foreign_keys": self.keys,
            "virtual_tables": self.virtual,
        }

    def counts(self) -> dict[str, int]:
        return {k: len(v) for k, v in self._objects().items()}

    def differences(self, other: "Shape") -> dict[str, int]:
        right = other._objects()
        return {
            k: sum(
                values.get(name) != right[k].get(name)
                for name in values.keys() | right[k].keys()
            )
            for k, values in self._objects().items()
        }
