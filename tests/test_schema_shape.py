"""Verify aggregate differences, especially when both readers have equal counts."""

import unittest

from equivalence.model import Unsupported
from equivalence.schema_shape import Shape


class StructuralChecks(unittest.TestCase):
    def test_order_and_both_directions_of_omission(self):
        a = ("a", "TEXT", False, None, False)
        b = ("b", "TEXT", False, None, False)
        left = Shape(tables={"first": [a, b], "second": [a]})
        right = Shape(tables={"first": [b, a], "third": [a]})
        self.assertEqual(left.counts(), right.counts())
        self.assertEqual(
            left.differences(right),
            {
                "tables": 2,
                "columns": 4,
                "indexes": 0,
                "foreign_keys": 0,
                "virtual_tables": 0,
            },
        )

    def test_width_and_shadow_names(self):
        fields = tuple(f"c{i}" for i in range(1994))
        Shape(virtual={"search": (fields, False)}).validate()
        with self.assertRaises(Unsupported):
            Shape(virtual={"search": (fields, True)}).validate()
        for suffix in ("", "_data", "_content", "_docsize", "_config", "_idx"):
            shape = Shape(
                tables={"samples": [("value", "TEXT", False, None, False)]},
                virtual={"search": (("value",), True)},
                indexes={"search" + suffix: ("samples", ("value",), False)},
            )
            with self.subTest(suffix=suffix), self.assertRaises(Unsupported):
                shape.validate()
