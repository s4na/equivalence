import unittest

from demo.store_flow import measure_changes, normalize, search_body
from equivalence.flows import compare_case


class StoreFlowTests(unittest.TestCase):
    def test_only_filter_order_is_ignored(self):
        a, b = {"term": {"x": 1}}, {"range": {"n": {"gt": 0}}}
        self.assertEqual(search_body({"bool": {"filter": []}}), {"bool": {}})
        self.assertEqual(
            search_body({"bool": {"filter": [a, b]}}),
            search_body({"bool": {"filter": [b, a]}}),
        )
        self.assertNotEqual(
            search_body({"sort": [a, b]}), search_body({"sort": [b, a]})
        )

    def test_missing_sql_is_not_a_link_regression(self):
        spec = {"path": "/prices", "member": 5, "method": "GET"}
        raw = {
            "http": {"status": 200, "body": {"revision": 1, "published": 1}},
            "params": {"member_id": 5},
            "steps": {"member.tier": "standard"},
            "links": {
                "revision": ["catalog_state.revision"],
                "published": ["catalog_state.published"],
            },
            "sql": [
                {"sql": "SELECT tier FROM members WHERE id=?", "args": [5]},
                {"sql": "SELECT * FROM catalog_state WHERE id=1", "args": []},
            ],
        }
        left = normalize(spec, raw)
        self.assertFalse(left["issues"])
        right = normalize(spec, {**raw, "sql": [{"sql": "SELECT NOW()", "args": []}]})
        self.assertEqual(compare_case(left, right)["result"], "unknown")

    def test_missing_cache_evidence_invalidates_variation(self):
        spec = {"path": "/products", "member": None, "method": "GET"}
        raw = {
            "http": {"status": 200, "body": {}},
            "params": {},
            "steps": {},
            "links": {},
            "sql": [],
        }
        trial = normalize(spec, raw)
        measure_changes(trial, trial, "size")
        self.assertIn("search", trial["issues"])
        self.assertIn("links", trial["issues"])
        self.assertEqual(compare_case(trial, trial)["result"], "unknown")
