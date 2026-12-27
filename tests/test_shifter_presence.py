"""Check write validation separately from permitted input and database failures."""

import unittest

from equivalence.model import Unsupported
from equivalence.shifter_diff import aspects, changes
from equivalence.shifter_responses import validate_response
from equivalence.shifter_sqlite import describe


def create_plan():
    return {
        "kind": "write",
        "route": {"method": "POST", "path": "/items"},
        "status": 201,
        "fields": [
            {"name": "id", "kind": "integer"},
            {"name": "title", "kind": "string"},
            {"name": "note", "kind": "string", "nullable": True},
        ],
        "write": {
            "action": "create",
            "table": "items",
            "record": True,
            "required_strings": ["note", "title"],
            "filter": {
                "mode": "require_permit",
                "root": "item",
                "fields": [{"key": "title", "kind": "scalar"}],
            },
        },
    }


class ConditionalWrites(unittest.TestCase):
    def test_update_can_validate_a_column_outside_the_patch(self):
        endpoint = create_plan()
        endpoint.update(route={"method": "PATCH", "path": "/items/:id"}, status=200)
        endpoint["write"].update(action="update", path_key="id")
        validate_response(endpoint, "rails")
        self.assertEqual(
            describe(endpoint, origin="rails"),
            {"operation": "update", "required_strings": 2, "validation_status": 422},
        )

    def test_changing_one_rule_without_changing_the_count_is_visible(self):
        def plan(*names):
            endpoint = create_plan()
            if names:
                endpoint["write"]["required_strings"] = list(names)
            else:
                del endpoint["write"]["required_strings"]
            validate_response(endpoint, "rails")
            return {"route": aspects("endpoint0", endpoint, "rails")}

        changed = [{"pattern": "route", "changed": ["validation"]}]
        self.assertEqual(changes(plan("title"), plan("note")), changed)
        self.assertEqual(changes(plan("title"), plan()), changed)
        self.assertEqual(changes(plan("title", "note"), plan("note", "title")), [])

    def test_missing_or_ambiguous_required_columns_fail_closed(self):
        for names in (None, [], "note", [[]], ["note", "note"], ["absent"], ["id"]):
            endpoint = create_plan()
            endpoint["write"]["required_strings"] = names
            with self.subTest(names=names), self.assertRaises(Unsupported):
                validate_response(endpoint, "rails")
        endpoint = create_plan()
        endpoint["fields"].append({"name": "note", "kind": "integer"})
        with self.assertRaises(Unsupported):
            validate_response(endpoint, "rails")

    def test_only_conditional_rails_saves_can_require_strings(self):
        endpoint = create_plan()
        with self.assertRaises(Unsupported):
            validate_response(endpoint, "go")
        for write in ({"record": 1}, {"record": False}, {"action": "destroy"}):
            bad = {**endpoint, "write": {**endpoint["write"], **write}}
            with self.subTest(write=write), self.assertRaises(Unsupported):
                validate_response(bad, "rails")
        for change in ({"kind": "json"}, {"status": 204}, {"route": {"method": "GET"}}):
            with self.subTest(change=change), self.assertRaises(Unsupported):
                validate_response({**endpoint, **change}, "rails")
