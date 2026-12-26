"""Check the mutation gate using tiny, disposable test suites."""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class MutationRunner(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.runner = root / "scripts/check_mutations.py"
        self.source = root / "src/equivalence/sample.py"
        self.suite = root / "tests/mutations/sample.toml"
        for path in (self.runner, self.source, self.suite):
            path.parent.mkdir(parents=True)
        shutil.copy(
            Path(__file__).parents[1] / "scripts/check_mutations.py", self.runner
        )
        self.source.with_name("__init__.py").touch()
        self.source.write_text("value = 1\n")
        (root / "tests/test_sample.py").write_text("""
import unittest
from equivalence.sample import value

class Sample(unittest.TestCase):
    def test_value(self):
        if value == 3:
            self.skipTest("disabled")
        self.assertEqual(1 / value, 1)
""")

    def check(self, cases):
        self.suite.write_text(f'tests = ["test_sample"]\nmutations = [\n{cases}\n]')
        before = self.source.read_bytes()
        result = subprocess.run(
            [sys.executable, str(self.runner), "sample"],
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
