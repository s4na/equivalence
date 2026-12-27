"""Standalone integer proofs use the same input coverage and overflow rules as HTTP."""

import json
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from equivalence import compare_functions
from equivalence.cli import main
from equivalence.model import Unsupported


class CalculationChecks(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(TemporaryDirectory()))
        self.go = self.work / "left.go"
        self.ruby = self.work / "right.rb"

    def evaluate(self, go, ruby, *, result="int", bits=64):
        self.go.write_text(
            "package main\nfunc adjust(x int) " + result + " { " + go + " }\n"
        )
        self.ruby.write_text("def adjust(y)\n" + ruby + "\nend\n")
        return compare_functions(self.go, self.ruby, input_bits=bits)

    def test_signed_input_width_does_not_change_the_go_value_width(self):
        go, ruby = "return x + 1", "y + 1"
        self.assertEqual(self.evaluate(go, ruby, bits=32)["result"], "equivalent")
        report = self.evaluate(go, ruby)
        self.assertEqual(report["functions"][0].get("witness"), {"argument": 2**63 - 1})
        self.assertEqual(report["inputs"], {"argument": [-(2**63), 2**63 - 1]})

    def test_intermediate_overflow_can_change_a_branch(self):
        go = "if x + 1 < x { return 9 } else { return 1 }"
        ruby = "if y + 1 < y\n9\nelse\nreturn 1\nend"
        self.assertEqual(self.evaluate(go, ruby, bits=32)["result"], "equivalent")
        report = self.evaluate(go, ruby)
        self.assertEqual(report["functions"][0].get("witness"), {"argument": 2**63 - 1})

    def test_negation_wraps_at_the_signed_minimum(self):
        report = self.evaluate("return -x", "-y")
        self.assertEqual(report["functions"][0].get("witness"), {"argument": -(2**63)})

    def test_endless_methods_keep_the_entire_expression(self):
        self.go.write_text("package main\nfunc adjust(x int) int { return x }\n")
        for expr, expected in (
            ("y", "equivalent"),
            ("-y", "different"),
            ("y + 1", "different"),
            ("[y]", "unknown"),
            ("!y", "unknown"),
        ):
            with self.subTest(expr=expr):
                self.ruby.write_text(f"def adjust(y) = {expr}\n")
                report = compare_functions(self.go, self.ruby)
                self.assertEqual(report["result"], expected)

    def test_a_boolean_condition_retains_its_boundary(self):
        go = "return !(x < 17) && x != 19"
        report = self.evaluate(go, "y > 17 && y != 19", result="bool")
        self.assertEqual(report["functions"][0].get("witness"), {"argument": 17})
        self.assertEqual(
            self.evaluate("return x == 1", "1", result="bool")["result"], "different"
        )

    def test_constants_are_typed_at_the_go_operation_or_return(self):
        for statement, result in (
            ("return 9223372036854775808", "int"),
            ("return x < 9223372036854775808", "bool"),
            ("return x + 9223372036854775808", "int"),
            ("return x == 1", "int"),
            ("return x", "bool"),
        ):
            with self.subTest(statement=statement):
                self.assertEqual(
                    self.evaluate(statement, "y", result=result)["result"], "unknown"
                )
        report = self.evaluate("return -9223372036854775808", "-9223372036854775808")
        self.assertEqual(report["result"], "equivalent")

    def test_unknown_on_unmodeled_syntax_and_ambiguous_sources(self):
        for go, ruby in (
            ("return x", "y / 2"),
            ("return x", "if y\n1\nelse\n2\nend"),
            ("return x", "puts y\ny"),
            ("return x", "y +"),
            ("return x", "if y > 1\n0\nend"),
            ("x = x + 1; return x", "y"),
            ("return helper(x)", "y"),
            ("return x << 2", "y"),
            ("return 010", "8"),
            ("return x", "y\nend\ndef adjust(y)\ny"),
        ):
            with self.subTest(go=go, ruby=ruby):
                self.assertEqual(self.evaluate(go, ruby)["result"], "unknown")

    def test_union_and_selection_keep_missing_functions_visible(self):
        self.go.write_text(
            "package main\nfunc one(n int) int{return n}\nfunc two(n int) int{return 0}"
        )
        self.ruby.write_text("def one(arg)\narg\nend\ndef three(n)\n0\nend\n")
        report = compare_functions(self.go, self.ruby)
        self.assertEqual(report["counts"], {"equivalent": 1, "unknown": 2})
        self.assertEqual(
            compare_functions(self.go, self.ruby, ["one"])["result"], "equivalent"
        )
        self.assertEqual(
            compare_functions(self.ruby, self.ruby)["counts"], {"equivalent": 2}
        )

    def test_mixed_results_and_explicit_input_limits(self):
        self.go.write_text(
            "package main\nfunc one(n int) int{return n}\nfunc two(n uint) int{return 0}"
        )
        self.ruby.write_text("def one(y)\ny + 1\nend\ndef two(y)\n0\nend")
        report = compare_functions(self.go, self.ruby)
        self.assertEqual(report["result"], "different")
        self.assertEqual(report["counts"], {"different": 1, "unknown": 1})
        with self.assertRaises(Unsupported):
            compare_functions(self.go, self.ruby, input_bits=16)

    def test_unsupported_files_are_never_imported(self):
        marker = self.work / "ran"
        self.go.write_text("package main\nfunc one(n int) int{return n}")
        self.ruby.write_text(f'File.write("{marker}", "bad")\ndef one(y)\ny\nend')
        self.assertEqual(compare_functions(self.go, self.ruby)["result"], "unknown")
        self.assertFalse(marker.exists())
        linked = self.work / "link.go"
        linked.symlink_to(self.go)
        self.assertEqual(compare_functions(self.go, linked)["result"], "unknown")

    def test_cli_selects_functions_and_reports_the_signed_argument(self):
        self.evaluate("return x >= 17", "y > 17", result="bool")
        report = self.work / "difference.json"
        argv = ["compare-functions", "--left", str(self.go), "--right", str(self.ruby)]
        with redirect_stdout(StringIO()) as log:
            self.assertEqual(
                main([*argv, "--function", "adjust", "--json", str(report)]), 1
            )
        self.assertEqual(json.loads(log.getvalue()), {"different": 1})
        self.assertEqual(
            json.loads(report.read_text())["functions"][0]["witness"], {"argument": 17}
        )
        with redirect_stdout(StringIO()):
            self.assertEqual(main([*argv, "--function", "absent"]), 2)
            self.evaluate("return x + 1", "y + 1")
            self.assertEqual(main([*argv, "--input-bits", "32"]), 0)
            self.ruby.write_text("invalid syntax (")
            self.assertEqual(main(argv), 2)
