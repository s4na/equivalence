"""Execute only the synthetic fixtures, separately from source discovery."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from equivalence import compare
from equivalence.runtime import observations, url_for

APPS = Path(__file__).resolve().parents[1] / "apps"
RAILS = APPS / "rails"
GO = APPS / "go"
QUOTE = "GET /quotes/:units"
STOCK = "GET /availability/:units"


def dispatch(root, paths):
    command = ["ruby", "probe.rb"] if root == RAILS else ["go", "run", "./cmd/server"]
    output = subprocess.run(
        command,
        cwd=root,
        check=True,
        input=json.dumps(paths),
        text=True,
        stdout=subprocess.PIPE,
        timeout=120,
        env={**os.environ, "GOWORK": "off"},
    )
    return [json.loads(line) for line in output.stdout.splitlines()]


class ApplicationComparison(unittest.TestCase):
    def test_routes_and_runtime(self):
        report = compare(RAILS, GO, [QUOTE, STOCK], verify_rails=True)
        self.assertEqual(report["counts"], {"equivalent": 2}, report)
        quote, stock = report["endpoints"]
        for endpoint in (quote, stock):
            self.assertEqual(endpoint["rails_verified"], ["left"])
        self.assertEqual(quote["paths"], [2, 2])
        self.assertEqual(quote["inputs"], {"path2": [-(2**31), 2**31 - 1]})
        self.assertIn(
            ["show", "Parcel.cost"], [list(edge) for edge in quote["calls"][0]]
        )
        self.assertTrue(
            any(
                a.endswith("application.Amount") and b.endswith("domain.Price")
                for a, b in quote["calls"][1]
            )
        )
        self.assertEqual(stock["paths"], [1, 1])
        # Expectations are independent of the translated expressions and the solver.
        cases = {
            "/quotes/-1": [422, {"error": "units"}],
            "/quotes/0": [422, {"error": "units"}],
            "/quotes/1": [200, {"total": 9}],
            "/quotes/4": [200, {"total": 18}],
            "/quotes/12": [200, {"total": 42}],
            "/quotes/13": [422, {"error": "units"}],
            "/quotes/invalid": [422, {"error": "units"}],
            "/availability/1": [200, {"allowed": True}],
            "/availability/13": [200, {"allowed": False}],
        }
        for root in (RAILS, GO):
            self.assertEqual(dispatch(root, list(cases)), list(cases.values()))
        generated = [
            url_for(r["endpoint"], p) for r in report["endpoints"] for p in r["probes"]
        ]
        self.assertIn("/quotes/12", generated)
        self.assertIn("/quotes/13", generated)
        self.assertEqual(dispatch(RAILS, generated), dispatch(GO, generated))

    def test_non_decimal_input_outside_symbolic_domain(self):
        path = "/quotes/2x"
        (left,) = dispatch(RAILS, [path])
        (right,) = dispatch(GO, [path])
        self.assertEqual(left, [200, {"total": 12}])
        self.assertEqual(right, [422, {"error": "units"}])
        (row,) = observations({path: {"http": left}}, {path: {"http": right}})
        self.assertEqual(row["layers"]["http"], "different")

    def variant(self, path, before, after):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = shutil.copytree(GO, Path(tmp.name) / "go")
        file = root / "internal" / path
        source = file.read_text()
        self.assertIn(before, source)
        file.write_text(source.replace(before, after))
        return root

    def test_detect_drift_and_replay_each_witness(self):
        mutations = [
            (
                "success amount",
                "domain/parcel.go",
                "units*3 + 6",
                "units*3 + 7",
                200,
                200,
            ),
            (
                "upper boundary",
                "domain/parcel.go",
                "units < 13",
                "units < 12",
                200,
                422,
            ),
            (
                "error status",
                "transport/handler.go",
                "WriteHeader(422)",
                "WriteHeader(400)",
                422,
                400,
            ),
            (
                "error body",
                "transport/handler.go",
                '"error": "units"',
                '"error": "range"',
                422,
                422,
            ),
        ]
        for label, path, old, new, left_status, right_status in mutations:
            with self.subTest(label=label):
                variant = self.variant(path, old, new)
                row = compare(RAILS, variant, [QUOTE])["endpoints"][0]
                self.assertEqual(row["result"], "different", row)
                url = url_for(QUOTE, row["witness"])
                (left,) = dispatch(RAILS, [url])
                (right,) = dispatch(variant, [url])
                self.assertEqual((left[0], right[0]), (left_status, right_status))
                self.assertNotEqual(left, right)

    def test_runtime_override_invalidates_only_affected_route(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = shutil.copytree(RAILS, Path(tmp) / "rails")
            with (root / "config/environment.rb").open("a") as config:
                config.write("Parcel.define_singleton_method(:cost) { |n| n }\n")
            report = compare(root, GO, [QUOTE, STOCK], verify_rails=True)
        quote, stock = report["endpoints"]
        self.assertEqual(quote["result"], "unknown")
        self.assertEqual(quote["reason"], "Ruby method location mismatch")
        self.assertEqual(stock["result"], "equivalent")

    def test_unmodeled_effect(self):
        variant = self.variant(
            "domain/parcel.go", "return units*3", 'println("observed"); return units*3'
        )
        self.assertEqual(compare(RAILS, variant, [QUOTE])["counts"], {"unknown": 1})
