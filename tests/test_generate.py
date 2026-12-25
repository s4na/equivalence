import json
import unittest
from urllib.parse import parse_qs, urlsplit

from equivalence.generate import generate
from equivalence.model import Unsupported

REQUEST = {"method": "GET", "path": "/bins"}
SIZE = {"type": "integer", "min": 1, "max": 5, "value": 3}


class GenerationTests(unittest.TestCase):
    def test_integer_boundaries_absence_and_repeated_values(self):
        cases = generate({"request": REQUEST, "query": {"size": SIZE}})
        queries = [
            parse_qs(urlsplit(c["path"]).query, keep_blank_values=True)
            for c in cases.values()
        ]
        self.assertEqual(queries[0], {"size": ["3"]})
        self.assertIn({}, queries)
        for value in ("0", "1", "2", "4", "5", "6", "invalid"):
            self.assertIn({"size": [value]}, queries)
        self.assertIn({"size": ["3", "1"]}, queries)
        self.assertIn({"size": ["1", "3"]}, queries)

    def test_paths_are_encoded_and_body_types_survive(self):
        spec = {
            "request": {"method": "PUT", "path": "/bins/{id}", "actor": 2},
            "path": {"id": {"type": "string", "value": "a/b?c#d"}},
            "body": {"size": SIZE, "visible": {"type": "boolean"}},
        }
        cases = list(generate(spec).values())
        self.assertEqual(cases[0]["path"], "/bins/a%2Fb%3Fc%23d")
        self.assertTrue(all(c["actor"] == 2 for c in cases))
        bodies = [json.loads(c["data"]) for c in cases]
        self.assertIs(bodies[0]["visible"], True)
        self.assertIs(type(bodies[0]["size"]), int)
        self.assertIn({"visible": False, "size": 0}, bodies)
        self.assertIn({"visible": None}, bodies)
        self.assertIn({}, bodies)

    def test_deterministic_budget_distributes_pairs(self):
        fields = {
            key: {"type": "enum", "values": ["x", "y"]} for key in ("c", "a", "b")
        }
        spec = {"request": REQUEST, "query": fields, "max_cases": 25}
        cases = generate(spec)
        self.assertEqual(len(cases), 25)
        self.assertEqual(
            cases, generate({**spec, "query": dict(sorted(fields.items()))})
        )
        paths = {case["path"] for case in cases.values()}
        self.assertEqual(len(paths), len(cases))
        for query in ("a=y&b=y&c=x", "a=y&b=x&c=y", "a=x&b=y&c=y"):
            self.assertIn("/bins?" + query, paths)

    def test_bad_domains_routes_and_budgets(self):
        base = {"request": REQUEST, "query": {"size": SIZE}}
        for override in (
            {"query": {}},
            {"query": {"x": {"type": "enum", "values": []}}},
            {"query": {"x": {**SIZE, "min": True}}},
            {"query": {"x": {**SIZE, "value": 0}}},
            {"request": {"method": "PUT", "path": "//example.invalid"}},
            {"request": {"method": "GET", "path": "/bins/{id}"}},
            {"request": {**REQUEST, "data": "{}"}, "body": {"size": SIZE}},
            {"path": {"extra": SIZE}},
            {"max_cases": 1},
            {"max_cases": 4097},
        ):
            with self.subTest(override=override), self.assertRaises(Unsupported):
                generate({**base, **override})
