"""Validate the expression grammar and its checked input independently of generation."""

import unittest

from equivalence.model import Unsupported
from equivalence.shifter_calculation import validate_calculation
from equivalence.shifter_diff import aspects, changes
from equivalence.shifter_path_checks import path_checks
from equivalence.shifter_responses import validate_response


def calculation(bits=16):
    return {
        "kind": "go_calculation",
        "status": 200,
        "route": {"method": "GET", "path": "/items/:key"},
        "content_type": "application/json",
        "calculation": [
            {"name": "active", "steps": ["x", "5", ">="]},
            {"name": "total", "steps": ["3", "x", "*", "6", "+"]},
        ],
        "path_checks": [{"name": "key", "bits": bits, "failure": {"status": 422}}],
    }


class Calculation(unittest.TestCase):
    def test_checked_input_is_separate_from_int64_arithmetic(self):
        for width in (8, 16, 32, 64):
            spec = calculation(width)
            validate_response(spec, "go")
            self.assertEqual(
                path_checks(spec, "go"),
                [
                    {
                        "segment": 2,
                        "kind": "go_int64",
                        "bits": width,
                        "invalid_status": 422,
                    }
                ],
            )

    def test_only_one_captured_integer_on_a_go_get_route(self):
        spec = calculation()
        with self.assertRaises(Unsupported):
            validate_response(spec, "rails")
        for bits in (True, 8.0, 0, 7, 65, None):
            with self.subTest(bits=bits), self.assertRaises(Unsupported):
                validate_response(calculation(bits), "go")
        check = spec["path_checks"][0]
        for change in (
            {"route": {"method": "POST", "path": "/items/:key"}},
            {"route": {"method": "GET", "path": "/items/*key"}},
            {"path_checks": []},
            {"path_checks": [check, check]},
            {"path_checks": [{**check, "name": "other"}]},
            {"path_checks": [{**check, "failure": {"status": 200}}]},
            {"path_checks": [{"name": "key", "failure": {"status": 400}}]},
            {"kind": "json"},
            {"json_object": []},
            {"status": 204},
            {"content_type": ""},
            {"args": []},
        ):
            with self.subTest(change=change), self.assertRaises(Unsupported):
                validate_response({**spec, **change}, "go")

    def test_field_count_order_and_keys(self):
        fields = [{"name": f"a-{i:02d}", "steps": ["x"]} for i in range(32)]
        validate_calculation(fields)
        for values in (
            None,
            [],
            fields + [{"name": "b", "steps": ["x"]}],
            fields[::-1],
            [fields[0]] * 2,
            [{"name": "ñ", "steps": ["x"]}],
            [{"name": "a"}],
            [{**fields[0], "other": 0}],
        ):
            with self.subTest(values=values), self.assertRaises(Unsupported):
                validate_calculation(values)

    def test_stack_and_literal_boundaries(self):
        def check(steps):
            validate_calculation([{"name": "a", "steps": steps}])

        longest = ["x"] + ["x", "-"] * 31
        check(longest)
        for op in ("==", "!=", "<", ">", "<=", ">="):
            check(["x", str(-(2**63)), "+", str(2**63 - 1), op])
        for bad in (
            "01",
            "+1",
            "-0",
            "1.0",
            "１",
            str(2**63),
            str(-(2**63) - 1),
            1,
            [],
        ):
            with self.subTest(bad=bad), self.assertRaises(Unsupported):
                check(["x", bad, "+"])
        for program in (
            None,
            [],
            "x",
            ["1"],
            ["x", "x"],
            ["x", "+", "2"],
            ["x", "2", "/"],
            ["x", "2", ">", "x", "+"],
            [*longest, "1", "+"],
        ):
            with self.subTest(program=program), self.assertRaises(Unsupported):
                check(program)

    def test_changes_to_expression_and_input_have_distinct_labels(self):
        def plan(spec):
            validate_response(spec, "go")
            return {"route": aspects("endpoint0", spec, "go")}

        original = plan(calculation())
        altered = calculation()
        altered["calculation"][1]["name"] = "value"
        self.assertEqual(changes(original, plan(altered))[0]["changed"], ["response"])
        self.assertEqual(
            changes(original, plan(calculation(8)))[0]["changed"], ["path_checks"]
        )
