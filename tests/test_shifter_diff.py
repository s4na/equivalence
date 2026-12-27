"""Check labels for plan differences with synthetic values only."""

import unittest
from copy import deepcopy

from equivalence.model import Unsupported
from equivalence.shifter_diff import aspects, changes


class PlanChanges(unittest.TestCase):
    def setUp(self):
        self.spec = {
            "kind": "exec",
            "status": 204,
            "route": {"method": "PATCH", "path": "/pages/:id", "line": 7},
            "exec": {
                "sql": "UPDATE pages SET size = ?, active = 1 WHERE id = ?",
                "bindings": [{"field": "size"}, {"path": "id"}],
                "input": {"fields": [{"name": "size", "kind": "integer"}]},
                "zero_rows": {"status": 404},
                "failure": {"status": 500},
            },
        }

    def diff(self, other):
        def index(endpoint):
            return {"route": aspects("endpoint0", endpoint, "go")}

        return changes(index(self.spec), index(other))

    def test_sql_values_bind_order_json_and_error_contracts_are_independent(self):
        command = self.spec["exec"]
        for key, value, label in (
            ("sql", command["sql"].replace("= 1", "= 0"), "sqlite_sql"),
            ("sql", command["sql"].replace("pages", "copies"), "sqlite_sql"),
            ("bindings", command["bindings"][::-1], "bindings"),
            ("input", {**command["input"], "strict": True}, "json_input"),
            ("zero_rows", {"status": 410}, "zero_rows"),
            ("failure", {"status": 500, "message": ""}, "failure"),
        ):
            other = deepcopy(self.spec)
            other["exec"][key] = value
            self.assertEqual(
                self.diff(other), [{"pattern": "route", "changed": [label]}]
            )

    def test_filter_locations_can_move_and_required_attributes_cannot(self):
        self.spec = {
            "route": self.spec["route"],
            "kind": "write",
            "write": {"filter": {"line": 8, "column": 5, "root": "page"}},
        }
        other = deepcopy(self.spec)
        other["route"]["line"] = 23
        other["write"]["filter"]["line"] = 19
        other["write"]["filter"]["column"] = 7
        self.assertEqual(self.diff(other), [])
        del other["write"]["filter"]["column"]
        self.assertEqual(self.diff(other), [])
        other["write"]["filter"]["root"] = "record"
        self.assertEqual(
            self.diff(other), [{"pattern": "route", "changed": ["filter"]}]
        )

    def test_permitted_key_named_column_still_matters(self):
        field = {"key": "column", "kind": "scalar"}
        self.spec = {
            "route": self.spec["route"],
            "kind": "write",
            "write": {"filter": {"fields": [field], "column": 5}},
        }
        other = deepcopy(self.spec)
        other["write"]["filter"]["fields"][0]["key"] = "size"
        self.assertEqual(
            self.diff(other), [{"pattern": "route", "changed": ["filter"]}]
        )

    def test_json_types_are_significant_and_new_options_need_review(self):
        self.spec = {
            "route": self.spec["route"],
            "kind": "json",
            "status": 200,
            "body": True,
        }
        self.assertEqual(
            self.diff({**self.spec, "body": 1}),
            [{"pattern": "route", "changed": ["response"]}],
        )
        with self.assertRaises(Unsupported):
            self.diff({**self.spec, "future_option": True})

    def test_changed_route_set_preserves_both_sides(self):
        self.assertEqual(
            changes({"a": {}}, {"b": {}}),
            [
                {"pattern": "a", "changed": ["removed"]},
                {"pattern": "b", "changed": ["added"]},
            ],
        )
