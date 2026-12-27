"""Validate path conversions independently of SQL and generated file checks."""

import unittest

from equivalence.model import Unsupported
from equivalence.shifter_diff import aspects
from equivalence.shifter_path_checks import path_checks


class PathChecks(unittest.TestCase):
    def setUp(self):
        self.spec = {
            "kind": "one",
            "route": {"path": "/items/:area/:key"},
            "args": [
                {"name": "key", "kind": "go_int64"},
                {"name": "area", "kind": "string"},
                {"name": "area", "kind": "go_int64"},
                {"name": "key", "kind": "go_int64"},
            ],
            "path_checks": [
                {"name": "area", "failure": {"status": 400}},
                {"name": "key", "failure": {"status": 422, "message": ""}},
            ],
        }

    def test_check_order_is_separate_from_sql_order(self):
        for kind in ("one", "list"):
            with self.subTest(kind=kind):
                self.assertEqual(
                    path_checks({**self.spec, "kind": kind}, "go"),
                    [
                        {
                            "segment": 2,
                            "kind": "go_int64",
                            "invalid_status": 400,
                            "bindings": [3],
                        },
                        {
                            "segment": 3,
                            "kind": "go_int64",
                            "invalid_status": 422,
                            "bindings": [1, 4],
                        },
                    ],
                )
        original = aspects("endpoint0", self.spec, "go")
        for key, label in (("args", "bindings"), ("path_checks", "path_checks")):
            updated = {**self.spec, key: self.spec[key][::-1]}
            other = aspects("endpoint0", updated, "go")
            self.assertEqual([k for k in original if original[k] != other[k]], [label])

    def test_unrelated_read_metadata_does_not_claim_go_checks(self):
        for kind in ("string", "rails_integer", "rails_boolean"):
            self.assertEqual(
                path_checks({"args": [{"kind": kind, "name": "key"}]}, "rails"), []
            )

    def test_only_complete_go_reads_can_supply_conversions(self):
        area, key = self.spec["path_checks"]
        for replacement in (
            {"kind": "exec"},
            {"route": {"path": "/items/:area/*key"}},
            {"route": {"path": "/items/:area/:other"}},
            {"path_checks": [area, area]},
            {"path_checks": [key]},
            {"path_checks": [area, {**key, "extra": True}]},
            {"path_checks": [area, {"name": "key"}]},
            {"path_checks": []},
            {"path_checks": None},
            {"args": self.spec["args"][:2]},
            {"args": [*self.spec["args"], {"name": "other", "kind": "string"}]},
            {"args": [*self.spec["args"], {"name": "key", "kind": "custom"}]},
        ):
            with self.subTest(replacement=replacement), self.assertRaises(Unsupported):
                path_checks({**self.spec, **replacement}, "go")
        with self.assertRaises(Unsupported):
            path_checks(self.spec, "rails")

    def test_error_responses_have_an_explicit_error_status(self):
        for failure in (
            None,
            {},
            {"status": True},
            {"status": 200},
            {"status": 600},
            {"status": 400, "message": None},
            {"status": 400, "future": False},
        ):
            with self.subTest(failure=failure), self.assertRaises(Unsupported):
                self.spec["path_checks"][1]["failure"] = failure
                path_checks(self.spec, "go")
