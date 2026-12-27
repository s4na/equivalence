"""Check the mutation gate using tiny, disposable test suites."""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import check_mutations


class MutationRunner(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.runner = root / "scripts/check_mutations.py"
        self.source = root / "src/equivalence/sample.py"
        self.suite = root / "tests/mutations/sample.toml"
        for path in (self.runner, self.source, self.suite):
            path.parent.mkdir(parents=True)
        shutil.copy(check_mutations.__file__, self.runner)
        self.source.with_name("__init__.py").touch()
        self.source.write_text("value = 1\n")
        self.tests = root / "tests/test_sample.py"
        self.tests.write_text("""
import unittest
from equivalence.sample import value

class Sample(unittest.TestCase):
    if value != 4:
        def test_present(self):
            self.assertTrue(value)

    def test_value(self):
        if value == 3:
            self.skipTest("disabled")
        self.assertEqual(1 / value, 1)
""")

    def check(self, cases, tests=("test_sample",)):
        self.suite.write_text(f"tests = {json.dumps(tests)}\nmutations = [\n{cases}\n]")
        before = self.source.read_bytes()
        result = subprocess.run(
            [sys.executable, str(self.runner), "--workers", "1", "sample"],
            text=True,
            capture_output=True,
            check=False,
            timeout=20,
        )
        self.assertEqual(self.source.read_bytes(), before)
        return result

    def test_only_test_failures_kill_mutants(self):
        killed = '["example", "sample", "different result", "1", "2"],'
        result = self.check(killed)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("killed 1/1", result.stdout)

        result = self.check(
            killed
            + """
            ["example", "sample", "equivalent", "1", "1.0"],
            ["example", "sample", "raises", "1", "0"],
            ["example", "sample", "skipped", "1", "3"],
            ["example", "sample", "syntax", "1", "("],
            ["example", "sample", "missing site", "x", "y"],
        """
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("killed 1/6, survived 1, invalid 4", result.stdout)

    def test_failing_baseline_stops_the_run(self):
        self.source.write_text("value = 2\n")
        result = self.check('["example", "sample", "also fails", "2", "5"],')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unchanged suite must pass", result.stderr)
        self.assertNotIn("killed", result.stdout)

    def test_mutant_losing_a_test_or_not_imported_is_invalid(self):
        self.source.with_name("unused.py").write_text("value = 1\n")
        result = self.check("""
            ["example", "sample", "loses one test and fails another", "1", "4"],
            ["example", "unused", "never loaded", "1", "2"],
        """)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Tests changed between runs", result.stdout)
        self.assertIn("Did not import the mutated module unused", result.stdout)
        self.assertIn("killed 0/2, survived 0, invalid 2", result.stdout)

    def test_missing_or_repeated_method_fails_before_mutation(self):
        case = '["example", "sample", "different result", "1", "2"],'
        method = "test_sample.Sample.test_value"
        result = self.check(case, [method])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("baseline passed 1 tests", result.stdout)
        self.assertNotEqual(self.check(case, [method, method]).returncode, 0)
        self.tests.write_text(self.tests.read_text() + "\nOther = Sample\n")
        alias = self.check(case, ["test_sample.Other.test_value"])
        self.assertIn("Missing or repeated tests", alias.stderr)
        self.tests.write_text(
            self.tests.read_text().replace("test_value", "test_other")
        )
        result = self.check(case, [method])
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("baseline passed", result.stdout)
        self.tests.unlink()
        result = self.check(case)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Missing test module", result.stderr)

    def prepare_suites(self):
        names = ("z", "a", "sample", "b", "c")
        for name in names:
            self.suite.with_name(f"{name}.toml").write_text(
                'tests = ["test_sample"]\nmutations = [["a", "sample", "change", "1", "2"]]\n'
            )
        (self.suite.parents[1] / "mutation_inventory.toml").write_text(
            "".join(f"{name} = [1, 1]\n" for name in names)
        )

    def test_inventory_before_sharding(self):
        with (
            patch.object(check_mutations, "SUITES", self.suite.parent),
            patch.object(check_mutations, "check_suite", return_value=True) as run,
            patch.object(sys, "argv", ["runner", "--shard", "1"]),
        ):
            # sample normally runs only on shard 2.
            for loss in ("suite", "tests", "mutations"):
                self.prepare_suites()
                if loss == "suite":
                    self.suite.unlink()
                else:
                    lines = self.suite.read_text().splitlines()
                    lines[int(loss == "mutations")] = f"{loss} = []"
                    self.suite.write_text("\n".join(lines))
                with (
                    self.subTest(loss=loss),
                    self.assertRaisesRegex(ValueError, "inventory"),
                ):
                    check_mutations.main()
                run.assert_not_called()

    def test_shards_partition_all_suites_in_sorted_order(self):
        self.prepare_suites()
        for shard, expected in [(1, ["a", "c", "z"]), (2, ["b", "sample"])]:
            with (
                patch.object(check_mutations, "SUITES", self.suite.parent),
                patch.object(check_mutations, "check_suite", return_value=True) as run,
                patch.object(
                    sys, "argv", ["runner", "--shard", str(shard), "--workers", "1"]
                ),
            ):
                self.assertEqual(check_mutations.main(), 0)
                self.assertEqual(
                    [call.args[0].stem for call in run.call_args_list], expected
                )
                self.assertTrue(
                    all(call.kwargs == {"workers": 1} for call in run.call_args_list)
                )
