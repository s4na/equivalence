"""Synthetic examples of complete and unsupported generated SQLite scripts."""

import unittest

from equivalence.model import Unsupported
from equivalence.schema_ddl import GUARD, read_ddl

PRIMARY = '"id" INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL'
TABLE = f'CREATE TABLE "labels" (\n  {PRIMARY}\n);\n'
KEY = 'CONSTRAINT "link" FOREIGN KEY ("label_id") REFERENCES "labels" ("id")'
VIRTUAL = 'CREATE VIRTUAL TABLE "words" USING fts5("text", "hint");\n'
INDEX = 'CREATE INDEX "lookup" ON "labels" ("id");\n'
END = "COMMIT;\n"


def table(*rows):
    return 'CREATE TABLE "samples" (\n  ' + ",\n  ".join(rows) + "\n);\n"


class SchemaDDL(unittest.TestCase):
    def test_preserves_order_defaults_forward_references_and_options(self):
        literal = "'A''s, DEFAULT 7); --\u2028B'"
        sql = (
            GUARD
            + table(
                '"label_id" INTEGER(4) NOT NULL',
                f'"title" VARCHAR(40) DEFAULT {literal} NOT NULL',
                '"saved" BOOLEAN DEFAULT FALSE',
                '"stamp" DATETIME(6) DEFAULT NULL',
                '"weight" FLOAT DEFAULT -1e+25',
                '"amount" BIGINT DEFAULT -9223372036854775808',
                KEY + " ON DELETE SET NULL ON UPDATE CASCADE",
            )
            + TABLE
            + 'CREATE VIRTUAL TABLE "words" USING fts5("text", "hint", tokenize=\'porter\');\n'
            + 'CREATE UNIQUE INDEX "pair" ON "samples" ("title", "label_id");\n'
            + INDEX
            + END
        )
        shape = read_ddl(sql)
        self.assertEqual(shape.tables["labels"], [("id", "INTEGER", True, None, True)])
        self.assertEqual(
            shape.tables["samples"],
            [
                ("label_id", "INTEGER(4)", True, None, False),
                ("title", "VARCHAR(40)", True, literal, False),
                ("saved", "BOOLEAN", False, "FALSE", False),
                ("stamp", "DATETIME(6)", False, "NULL", False),
                ("weight", "FLOAT", False, "-1e+25", False),
                ("amount", "BIGINT", False, "-9223372036854775808", False),
            ],
        )
        self.assertEqual(
            shape.keys,
            {("samples", "link"): ("label_id", "labels", "SET NULL", "CASCADE")},
        )
        self.assertEqual(shape.virtual, {"words": (("text", "hint"), True)})
        self.assertEqual(
            shape.indexes,
            {
                "lookup": ("labels", ("id",), False),
                "pair": ("samples", ("title", "label_id"), True),
            },
        )

    def test_optional_clauses_stay_absent(self):
        child = table('"label_id" BIGINT', KEY + " ON UPDATE RESTRICT")
        shape = read_ddl(GUARD + TABLE + child + END)
        self.assertEqual(
            shape.keys["samples", "link"], ("label_id", "labels", "", "RESTRICT")
        )
        self.assertEqual(
            read_ddl(GUARD + VIRTUAL + END).virtual,
            {"words": (("text", "hint"), False)},
        )

    def test_requires_complete_guarded_script_and_generated_order(self):
        valid = GUARD + TABLE + END
        for sql in (
            TABLE + END,
            GUARD + TABLE,
            GUARD + END,
            valid.replace("ready = 1", "ready = 0"),
            valid + "DROP TABLE hidden;\n",
            GUARD + TABLE + "PRAGMA user_version = 1;\n" + END,
            GUARD + TABLE.replace(");", ") STRICT;") + END,
            GUARD + TABLE.replace(PRIMARY, PRIMARY + ",") + END,
            GUARD + VIRTUAL + TABLE + END,
            GUARD + TABLE + INDEX + VIRTUAL + END,
            GUARD + TABLE + table('"label_id" INTEGER', KEY, '"tag" JSON') + END,
        ):
            with self.subTest(sql=sql), self.assertRaises(Unsupported):
                read_ddl(sql)

    def test_rejects_unrecognized_columns_and_unquoted_expressions(self):
        for row in (
            '"id" INTEGER',
            '"sqlite_internal" INTEGER',
            '"Field" TEXT',
            '"value" TIMESTAMP',
            '"value" VARCHAR(0)',
            '"value" DATETIME(7)',
            '"value" INTEGER(1) DEFAULT 128',
            '"value" FLOAT DEFAULT 1.0e+999',
            '"value" FLOAT DEFAULT 1e-9999',
            '"value" FLOAT DEFAULT 1e-999999999999999999999',
            '"value" FLOAT DEFAULT 1.00000000000000001',
            '"value" BOOLEAN DEFAULT 1',
            '"value" DATETIME DEFAULT CURRENT_TIMESTAMP',
            '"value" TEXT DEFAULT (hidden())',
            "\"value\" TEXT DEFAULT 'a' || 'hidden'",
            "\"value\" TEXT DEFAULT 'x'); DROP TABLE hidden; --",
        ):
            with self.subTest(row=row), self.assertRaises(Unsupported) as error:
                read_ddl(GUARD + table(row) + END)
            self.assertNotIn("hidden", str(error.exception))

    def test_rejects_duplicates_collisions_and_dangling_references(self):
        column = '"label_id" INTEGER'
        for body in (
            TABLE + TABLE,
            table(PRIMARY, PRIMARY),
            table(column, column),
            TABLE + INDEX + INDEX,
            VIRTUAL + VIRTUAL,
            VIRTUAL.replace('"hint"', '"text"'),
            TABLE.replace('"labels"', '"words_data"') + VIRTUAL,
            TABLE + INDEX.replace('"lookup"', '"labels"'),
            INDEX,
            TABLE + INDEX.replace('"id"', '"missing"'),
            TABLE + INDEX.replace('"id"', '"id", "id"'),
            TABLE + table(column, KEY, KEY),
            table(column, KEY),
            table(column, KEY) + TABLE.replace(PRIMARY, '"kind" TEXT'),
            TABLE + table('"label_id" TEXT', KEY),
            TABLE + table(PRIMARY, KEY),
        ):
            with self.subTest(body=body), self.assertRaises(Unsupported):
                read_ddl(GUARD + body + END)
