"""Exercise staged record values independently of source discovery."""

import unittest
from types import SimpleNamespace

from equivalence.rails_persistence import _SAVED, prepare_attributes


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.state = SimpleNamespace(
            initializers={1: {"label": 4, "rank": 5}},
            writes={(1, "label"): 8, (1, "@links"): 9, (2, "rank"): 11},
        )

    def test_first_save_uses_latest_columns_of_one_record(self):
        first, columns = prepare_attributes(
            self.state, None, 1, "save!", None, [], [], {}
        )
        self.assertTrue(first)
        self.assertEqual(columns, {"label": 8, "rank": 5})
        self.assertEqual(self.state.initializers[1]["label"], 4)

    def test_save_marker_is_per_record(self):
        self.state.writes[2, _SAVED] = 7
        self.assertTrue(
            prepare_attributes(self.state, None, 1, "save", None, [], [], {})[0]
        )
        self.state.writes[1, _SAVED] = 12
        self.assertEqual(
            prepare_attributes(self.state, None, 1, "save", None, [], [], {}),
            (False, {}),
        )
