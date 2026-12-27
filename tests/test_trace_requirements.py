"""Exercise the evidence boundary without a live application."""

import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from equivalence.cli import main
from equivalence.model import Unsupported
from equivalence.runtime import observations
from equivalence.trace_requirements import TraceRequirements


class TraceFields(unittest.TestCase):
    def test_nested_fields_and_array_positions(self):
        source = {"headers": {"x/y~": None}, "0": {"": 0}, "items": [False, "", 1]}
        for key in ("headers/x~1y~0", "0/", "items/0", "items/1", "items/2"):
            plan = TraceRequirements(fields=["/http/" + key])
            self.assertTrue(plan.covers("case", "http", source), key)
        for key in (
            "items/01",
            "items/-1",
            "items/٣",
            "items/3",
            "items/1/name",
            "headers/x",
        ):
            plan = TraceRequirements(fields=["/http/" + key])
            self.assertFalse(plan.covers("case", "http", source), key)

    def test_reject_invalid_pointers_without_quoting_input(self):
        for key in (
            "http/status",
            "/http",
            "/extra/secret",
            "/http/~",
            "/http/~2",
            [],
            {},
            None,
        ):
            with self.subTest(key=key):
                with self.assertRaises(Unsupported) as error:
                    TraceRequirements(cases={"case": [key]})
                self.assertNotIn("secret", str(error.exception))
                with self.assertRaises(Unsupported):
                    TraceRequirements(fields=[key])

    def test_missing_fields_do_not_hide_known_differences(self):
        left = {"demo": {"http": {"status": 409}, "sqlite": []}}
        right = {"demo": {"http": {"status": 400}, "sqlite": []}}
        fields = ["/http/body", "/sqlite/0/label"]
        result = observations(left, right, fields=fields)
        self.assertEqual(
            result[0]["layers"], {"http": "different", "sqlite": "unknown"}
        )
        self.assertEqual(
            observations(left, left)[0]["layers"], {"http": "match", "sqlite": "match"}
        )

    def test_case_requirements_add_to_global_ones(self):
        data = {
            "a": {"http": {"status": 204}},
            "b": {"http": {"status": 200, "body": None}},
        }
        result = observations(
            data,
            data,
            fields=["/http/status"],
            requirements={
                "a": ["/http/body", "sqlite"],
                "b": ["/http/body"],
                "c": ["/sqlite/0"],
            },
        )
        self.assertEqual(
            [r["layers"] for r in result],
            [
                {"http": "unknown", "sqlite": "unknown"},
                {"http": "match"},
                {"http": "unknown", "sqlite": "unknown"},
            ],
        )
        self.assertEqual(
            observations(
                data, data, fields=["/http/body"], requirements={"a": ["http"]}
            )[0]["layers"]["http"],
            "unknown",
        )

    def test_cli_missing_both_and_report_privacy(self):
        with TemporaryDirectory() as root:
            p = Path(root) / "sample.json"
            p.write_text('{"private-case":{"http":{"status":200,"body":null}}}')
            report = Path(root) / "report.json"
            args = [
                "traces",
                "--left",
                str(p),
                "--right",
                str(p),
                "--require-field",
                "/http/body",
            ]
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                self.assertEqual(main(args), 0)
                self.assertEqual(
                    main(
                        [
                            *args,
                            "--require-field",
                            "/http/private-path",
                            "--json",
                            str(report),
                        ]
                    ),
                    2,
                )
                with self.assertRaises(SystemExit) as error:
                    main([*args, "--require-field", "/wrong/name"])
                self.assertEqual(error.exception.code, 2)
            self.assertNotIn("private", report.read_text())
            self.assertEqual(
                json.loads(report.read_text())["counts"], {"http": {"unknown": 1}}
            )
