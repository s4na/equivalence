"""Check recovery evidence without opening a database or launching a driver."""

import unittest

from equivalence import batch_recovery_plan as plan
from equivalence.model import Unsupported


class RecoveryPlan(unittest.TestCase):
    def setUp(self):
        self.spec = {
            "batch": {"kind": "apply", "args": {}},
            "table": "items",
            "keys": [2, "2"],
            "set": {"done": 1},
            "stop_after": 1,
        }

    def test_key_types_and_value_types_must_match(self):
        plan.validate(self.spec)
        rows = {"[2]": {"done": 0}, '["2"]': {"done": 0}}
        snapshot = {"items": rows}
        self.assertTrue(plan.pending(self.spec, snapshot))
        self.assertFalse(plan.finished(self.spec, snapshot))
        rows["[2]"]["done"] = 1
        rows['["2"]']["done"] = True
        self.assertFalse(plan.pending(self.spec, snapshot))
        self.assertFalse(plan.finished(self.spec, snapshot))
        rows['["2"]']["done"] = 1
        self.assertTrue(plan.finished(self.spec, snapshot))
        changes = {key: {"after": row} for key, row in rows.items()}
        self.assertTrue(plan.changes_match([2, "2"], changes, {"done": 1}))
        self.assertFalse(plan.changes_match([2], changes, {"done": 1}))

    def test_committed_pages_preserve_duplicates_for_the_delivery_check(self):
        self.assertEqual(plan.committed_ids({"pages": [[2], [2, "2"]]}), [2, 2, "2"])
        for invalid in (None, [[]], [[False]], [[""]]):
            with self.assertRaisesRegex(ValueError, "missing committed pages"):
                plan.committed_ids({"pages": invalid})
        with self.assertRaises(Unsupported):
            plan.validate({**self.spec, "keys": [2, True]})
