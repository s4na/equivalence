"""Test the reader's wire format with an independent two-table schema."""

import hashlib
import unittest

from equivalence.state import MySQLSnapshot, delta, fingerprint, source_changes

COLUMNS = [
    ["bays", "InnoDB", "number", "int", "1", "2", "5", "41"],
    ["bays", "InnoDB", "zone", "varchar", "2", "1", "5", "41"],
    ["bays", "InnoDB", "note", "text", "3", "0", "5", "41"],
    ["bays", "InnoDB", "sample", "varbinary", "4", "0", "5", "41"],
    ["fleets", "InnoDB", "id", "bigint", "1", "1", "5", "41"],
]
ROW = ["V32", "V41", "V090AE69DB1", "V00FF"]
EMPTY = [["rows", "0"], ["end"]]


def reader(*captures):
    batches = iter([COLUMNS, *captures])
    return MySQLSnapshot(lambda sql: next(batches))


class TestState(unittest.TestCase):
    def test_snapshot_fingerprint_preserves_the_capture_format(self):
        snapshot = {"bays": {"[2]": {"zone": "A", "number": 2}}}
        canonical = b'{"bays":{"[2]":{"number":2,"zone":"A"}}}'
        self.assertEqual(fingerprint(snapshot), hashlib.sha256(canonical).hexdigest())
        with self.assertRaises(ValueError):
            fingerprint({"value": float("nan")})

    def test_composite_key_newlines_binary_and_null(self):
        read = reader(COLUMNS + [["rows", "2"], ROW, ["V33", "V41", "V", "N"]] + EMPTY)
        bays = read()
        self.assertEqual(
            bays["bays"]['["A",2]'],
            {
                "number": 2,
                "zone": "A",
                "note": "\t\n東",
                "sample": {"type": "varbinary", "hex": "00ff"},
            },
        )
        self.assertEqual(bays["bays"]['["A",3]']["note"], "")
        self.assertIsNone(bays["bays"]['["A",3]']["sample"])
        self.assertEqual(bays["fleets"], {})

    def test_before_and_after_commit_and_rollback(self):
        initial = COLUMNS + [["rows", "0"]] + EMPTY
        saved = COLUMNS + [["rows", "1"], ROW] + EMPTY
        read = reader(initial, initial, saved)
        before, rollback, committed = read(), read(), read()
        self.assertEqual(delta(before, rollback), {})
        row = committed["bays"]['["A",2]']
        self.assertEqual(
            delta(before, committed),
            {"bays": {'["A",2]': {"before": None, "after": row}}},
        )
        self.assertEqual(source_changes(committed, before), ["bays.*"])
        self.assertIsNone(delta(committed, before)["bays"]['["A",2]']["after"])

    def test_changed_columns_and_schema(self):
        a = {"stats": {"[1]": {"n": 1, "x": None}, "[2]": {"n": 4, "x": ""}}}
        b = {"stats": {"[1]": {"n": True, "x": ""}, "[2]": {"n": 0, "x": ""}}}
        self.assertEqual(source_changes(a, b), ["stats.n", "stats.x"])
        for missing in ({}, {"other": {}}, {"stats": {"[1]": {"n": 1}}}):
            with self.assertRaises(ValueError):
                delta(a, missing)

    def test_partial_or_unsupported_metadata(self):
        for metadata in (
            [],
            COLUMNS[:-1],
            [["a", "InnoDB", "c", "int", "1", "0", "1", "41"]],
            [["a", "MyISAM", "c", "int", "1", "1", "1", "41"]],
            [["a`", "InnoDB", "c", "int", "1", "1", "1", "41"]],
        ):
            with self.assertRaises(ValueError):
                MySQLSnapshot(lambda sql, rows=metadata: rows)

    def test_missing_duplicate_or_truncated_wire_rows_fail_closed(self):
        for rows in (
            [["rows", "2"], ROW, ROW] + EMPTY,
            [["rows", "2"], ROW] + EMPTY,
            [["rows", "1"], ROW[:-1]] + EMPTY,
            [["rows", "1"], ["N", *ROW[1:]]] + EMPTY,
            [["rows", "1"], [*ROW[:-1], "NULL"]] + EMPTY,
            [["rows", "1"], ROW, ["rows", "0"]],
            [["rows", "0"]] + EMPTY + [["end"]],
        ):
            with self.assertRaises(ValueError):
                reader(COLUMNS + rows)()
