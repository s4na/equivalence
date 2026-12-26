import unittest

import z3

from equivalence.engine import prove
from equivalence.follow import compare_executions, expand, extract
from equivalence.model import Graph, Reply, Unsupported


class RawInputs(unittest.TestCase):
    def test_wire_order(self):
        self.assertEqual(
            expand(["/x/:id?k=%2B&k="], ["4"], "n"),
            [
                "/x/4?k=%2B&k=" + suffix
                for suffix in (
                    "",
                    "&n=",
                    "&n=3",
                    "&n=3&n=7",
                    "&n=7&n=3",
                    "&n=3&n=3",
                    "&n=3x",
                    "&n=-1",
                    "&n=2147483647",
                    "&n=2147483648",
                    "&n=-2147483649",
                    "&n=9223372036854775808",
                    "&n=-9223372036854775809",
                )
            ],
        )
        for key in ["n", "n&x", "", "n[]"]:
            with self.assertRaises(Unsupported):
                expand(["/x?%6e=3"], [], key)
        with self.assertRaises(Unsupported):
            expand(["/x/:v"], ["1", "2", "3"], "n")

    @staticmethod
    def run_case(*values, partial=False, status=200):
        record = {
            "path": "/x",
            "pattern": "handler",
            "events": [{"phase": "line", "text": ""}],
            "body": "",
            "location": "",
            "status": status,
            "partial": partial,
            "observations": [
                {"op": "read", "key": "n", "value": value} for value in values
            ],
        }
        return extract([record], ["/x"])

    def test_diagnostics_are_not_http(self):
        left = self.run_case("n:3")
        for right, reads, http in [
            (self.run_case("n:3", "n:3"), "match", "match"),
            (self.run_case("n:7"), "different", "match"),
            (self.run_case("n:3", "n:4"), "unknown", "match"),
            (self.run_case(None), "unknown", "match"),
            (self.run_case(), "unknown", "match"),
            (self.run_case("n:3", partial=True), "unknown", "unknown"),
            (self.run_case(partial=True, status=422), "unknown", "different"),
        ]:
            with self.subTest(reads=reads, http=http):
                report = compare_executions(left, right, "n")
                self.assertEqual(report["http_counts"], {http: 1})
                self.assertEqual(report["endpoints"][0]["query"]["reads"], reads)

    def test_coverage(self):
        ok = Reply(200, {})
        n = z3.Int("n")
        total = Graph(exits=[(z3.BoolVal(True), ok)])
        part = Graph(exits=[(n <= 0, ok)])
        for pair, bounds, expected in [
            ([total, total], [1, 0], "unknown"),
            ([total, part], [-1, 1], "unknown"),
            ([part, part], [-1, 1], "unknown"),
            ([total, Graph()], [0, 0], "unknown"),
            ([part, total], [-1, 0], "equivalent"),
        ]:
            self.assertEqual(prove(pair, {"n": bounds})["result"], expected)
