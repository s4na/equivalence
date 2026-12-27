"""Check generated readers without parsing a controller or resolving a model."""

import unittest

from equivalence.rails_attributes import reader_column


class AttributeTests(unittest.TestCase):
    def test_predicate_uses_enum_column_only_for_an_exact_value_name(self):
        enums = {"open": ("phase", 1)}
        self.assertEqual(reader_column("open", enums), ("open", None))
        self.assertEqual(reader_column("open?", enums)[0], "phase")
        self.assertEqual(reader_column("opens?", enums)[0], "opens")

    def test_specialized_reader_takes_precedence_over_predicate(self):
        for suffix in ("_came_from_user?", "_before_type_cast", "_for_database"):
            name = "code" + suffix
            self.assertEqual(
                reader_column(name, {}),
                ("code", "assumed generated attribute reader: " + name),
            )
