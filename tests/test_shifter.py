"""Inspect synthetic route tables without executing an input application."""

import hashlib
import json
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from equivalence.cli import main
from equivalence.shifter import inspect_shifter


class GeneratedBindings(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.tool = Path(sys.executable).resolve()
        self.run = self.enterContext(patch("equivalence.shifter_bundle.subprocess.run"))
        self.route = {
            "method": "GET",
            "path": "/items/:id",
            "target": "items#show",
            "file": "source.rb",
            "line": 12,
        }
        self.plan = {
            "origin": "rails",
            "routes": [self.route],
            "endpoints": [
                {
                    "kind": "one",
                    "route": self.route,
                    "status": 200,
                    "sql": "SELECT size FROM things WHERE id = ?",
                    "args": [{"name": "id", "kind": "string"}],
                    "fields": [{"name": "size", "kind": "integer"}],
                    "missing_status": 404,
                }
            ],
            "issues": [],
        }
        self.router = {
            "format": "shifter-routes-v1",
            "routes": [{**self.route, "target": "endpoint0"}],
        }

    def sample(self, target="to-go"):
        if target == "to-go":
            entry, marker = "main.go", "//"
            directory = self.root / "shifted"
            directory.mkdir()
            table = directory / "routes.json"
            (directory / "router.go").write_text(
                'package shifted\nfunc bind() { mux.Handle("GET /items/{id}", handler) }'
            )
        else:
            entry, marker = "config/environment.rb", "#"
            directory = self.root / "config"
            directory.mkdir()
            table = self.root / "routes.json"
            (directory / "routes.rb").write_text(
                'Rails.application.routes.draw do\n get "/items/:id", to: target\nend'
            )
        table.write_text(json.dumps(self.router))
        doc = {"format": "shifter-app-v1", "target": target, **self.plan}
        raw = json.dumps(doc).encode()
        (self.root / "shifter.json").write_bytes(raw)
        prefix = "package main\n" if target == "to-go" else ""
        (self.root / entry).write_text(
            prefix
            + f"{marker} shifter.json SHA-256: {hashlib.sha256(raw).hexdigest()}\n"
        )
        self.run.return_value = subprocess.CompletedProcess(
            [], 0, json.dumps(self.plan)
        )

    def counterpart(self, status=200):
        self.sample()
        original = self.run.return_value
        other = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.plan["endpoints"][0]["status"] = status
        with patch.object(self, "root", other):
            self.sample("to-rails")
        self.run.side_effect = [original, self.run.return_value]
        return other

    def inspect(self):
        return inspect_shifter(self.root, self.tool)

    def unknown(self):
        report = self.inspect()
        self.assertEqual(report["result"], "unknown")
        self.assertEqual(report["routes"], [])
        self.assertNotIn("source.rb", json.dumps(report))

    def test_go_router_and_verified_entry_share_one_binding(self):
        self.sample()
        result = self.inspect()
        self.assertEqual(result["result"], "candidates")
        self.assertEqual(
            result["routes"],
            [
                {
                    "pattern": "GET /items/:",
                    "handler": "endpoint0",
                    "kind": "one",
                    "status": 200,
                    "sqlite": {
                        "operation": "select",
                        "path_bindings": 1,
                        "missing_status": 404,
                    },
                }
            ],
        )
        args = self.run.call_args.args[0]
        self.assertEqual(args[:3], [self.tool, "app", "to-rails"])
        self.assertNotEqual(args[3], self.root)
        self.assertFalse(args[3].exists())

    def check_response_difference(self, change):
        self.sample()
        original = self.run.return_value
        other = Path(self.enterContext(TemporaryDirectory())).resolve()
        change()
        with patch.object(self, "root", other):
            self.sample("to-rails")
        self.run.side_effect = [original, self.run.return_value]
        report = inspect_shifter(self.root, self.tool, against=other)
        self.assertEqual(report["result"], "plan_difference")
        self.assertEqual(
            report["differences"],
            [{"pattern": "GET /items/:", "changed": ["response"]}],
        )
        self.assertNotIn("private", json.dumps(report))
        return report

    def redirect(self, destination):
        self.route.update(target=destination, path_style="rails")
        self.router["routes"][0]["path_style"] = "rails"
        self.plan["endpoints"] = [
            {"kind": "rails_redirect", "status": 301, "route": self.route}
        ]

    def test_redirect_destination_is_not_an_ignored_handler_name(self):
        self.redirect("redirect:301:/private-old/:id")
        self.check_response_difference(
            lambda: self.redirect("redirect:301:/private-new/:id")
        )

    def test_unbound_redirect_parameter_is_unknown(self):
        self.redirect("redirect:301:/private/:other")
        self.sample()
        self.unknown()

    def go_object(self, fields):
        self.plan["origin"] = "go"
        self.plan["endpoints"] = [
            {
                "kind": "go_json_object",
                "status": 200,
                "route": self.route,
                "content_type": "application/json",
                "json_object": fields,
            }
        ]

    def test_go_json_field_order_matters_even_with_identical_values(self):
        fields = [{"name": "private", "utc": True}, {"name": "count", "literal": 1}]
        self.go_object(fields)
        self.check_response_difference(fields.reverse)

    def test_go_json_clock_differs_from_a_literal(self):
        self.go_object([{"name": "when", "utc": True}])
        self.check_response_difference(
            lambda: self.go_object([{"name": "when", "literal": "private"}])
        )

    def test_go_json_duplicate_clock_is_unknown(self):
        self.go_object([{"name": "first", "utc": True}, {"name": "other", "utc": True}])
        self.sample()
        self.unknown()

    def test_go_calculation_difference_keeps_expression_private(self):
        self.plan["origin"] = "go"
        steps = ["x", "81371", ">="]
        self.plan["endpoints"] = [
            {
                "kind": "go_calculation",
                "status": 200,
                "route": self.route,
                "content_type": "application/json",
                "calculation": [{"name": "private", "steps": steps}],
                "path_checks": [{"name": "id", "bits": 32, "failure": {"status": 400}}],
            }
        ]

        def change_comparison():
            steps[-1] = ">"

        report = self.check_response_difference(change_comparison)
        self.assertNotIn("81371", json.dumps(report))

    def test_path_error_message_differences_do_not_reveal_the_message(self):
        self.plan["origin"] = "go"
        response = {"status": 400, "message": "invalid number"}
        self.plan["endpoints"][0].update(
            path_checks=[{"name": "id", "failure": response}],
            args=[{"name": "id", "kind": "go_int64"}],
        )
        self.sample()
        original = self.run.return_value
        other = Path(self.enterContext(TemporaryDirectory())).resolve()
        response["message"] = "other number"
        with patch.object(self, "root", other):
            self.sample("to-rails")
        self.run.side_effect = [original, self.run.return_value]
        report = inspect_shifter(self.root, self.tool, against=other)
        self.assertEqual(report["result"], "plan_difference")
        self.assertEqual(
            report["differences"],
            [{"pattern": "GET /items/:", "changed": ["path_checks"]}],
        )
        self.assertNotIn("number", json.dumps(report))
        self.assertNotIn("SELECT", json.dumps(report))
        self.assertEqual(
            report["routes"][0]["path_checks"],
            [
                {
                    "segment": 2,
                    "kind": "go_int64",
                    "invalid_status": 400,
                    "bindings": [1],
                }
            ],
        )

    def test_go_list_with_shared_error_writer_has_no_parent_lookup(self):
        self.plan["origin"] = "go"
        self.plan["endpoints"][0].update(
            kind="list",
            missing={"error": "unavailable"},
            failure_status=500,
            failure={"error": "failed"},
        )
        other = self.counterpart()
        report = inspect_shifter(self.root, self.tool, against=other)
        self.assertEqual(report["result"], "candidates")
        self.assertEqual(report["differences"], [])
        for plan in (report, report["against"]):
            self.assertEqual(
                plan["routes"][0]["sqlite"],
                {"operation": "select", "path_bindings": 1, "failure_status": 500},
            )
        self.assertNotIn("unavailable", json.dumps(report))

    def test_parent_table_and_missing_body_changes_have_private_labels(self):
        endpoint = self.plan["endpoints"][0]
        endpoint.update(
            kind="list",
            parent_table="containers",
            sql="SELECT size FROM things WHERE container_id = ?",
            args=[{"name": "id", "kind": "rails_integer"}],
            missing={"error": "not here"},
        )
        self.sample()
        original = self.run.return_value
        other = Path(self.enterContext(TemporaryDirectory())).resolve()
        endpoint.update(parent_table="groups", missing={"error": "gone"})
        with patch.object(self, "root", other):
            self.sample("to-rails")
        self.run.side_effect = [original, self.run.return_value]
        report = inspect_shifter(self.root, self.tool, against=other)
        self.assertEqual(report["result"], "plan_difference")
        self.assertEqual(
            report["differences"],
            [{"pattern": "GET /items/:", "changed": ["parent_lookup", "missing"]}],
        )
        lookup = report["routes"][0]["sqlite"]["parent_lookup"]
        self.assertEqual(lookup["segment"], 2)
        for private in ("containers", "groups", "SELECT", "not here", "gone"):
            self.assertNotIn(private, json.dumps(report))

    def test_integer_binding_without_checks_is_unknown(self):
        self.plan["origin"] = "go"
        self.plan["endpoints"][0]["args"][0]["kind"] = "go_int64"
        self.sample()
        self.unknown()

    def test_optional_root_tail_requires_the_recorded_bind_and_empty_default(self):
        self.plan["origin"] = "go"
        self.route.update(path="/*rest", path_style="go", empty_tail=True)
        self.plan["endpoints"] = [{"kind": "empty", "status": 204, "route": self.route}]
        self.router["routes"] = [{**self.route, "target": "endpoint0"}]
        self.sample("to-rails")
        file = self.root / "config/routes.rb"
        source = """Rails.application.routes.draw do
  get "/(*rest)", to: bind.call("GET", "/*rest", "endpoint0", "main.go", 4), format: false, defaults: { rest: "" }
end"""
        file.write_text(source)
        self.assertEqual(self.inspect()["routes"][0]["pattern"], "GET /*")
        for before, after in (
            ("/(*rest)", "/*rest"),
            ('"/*rest"', '"/*other"'),
            ('rest: ""', 'rest: "bad"'),
        ):
            file.write_text(source.replace(before, after))
            self.unknown()
        file.write_text(source)
        self.run.reset_mock()
        for flag in (False, "true", 1):
            self.router["routes"][0]["empty_tail"] = flag
            (self.root / "routes.json").write_text(json.dumps(self.router))
            self.unknown()
        self.run.assert_not_called()

    def test_rails_router_uses_reverse_inspection(self):
        self.sample("to-rails")
        self.assertEqual(self.inspect()["result"], "candidates")
        self.assertEqual(self.run.call_args.args[0][2], "to-go")

    def test_unverified_files_or_different_plan_cannot_supply_candidates(self):
        self.sample()
        self.run.return_value.returncode = 1
        self.unknown()
        self.run.return_value = subprocess.CompletedProcess([], 0, '{"routes":[]}')
        self.unknown()
        self.run.side_effect = subprocess.TimeoutExpired("tool", 30)
        self.unknown()

    def test_different_handler_target_or_declaration_is_not_enough(self):
        self.router["routes"][0]["target"] = "endpoint1"
        self.sample()
        self.unknown()
        self.router["routes"][0]["target"] = "endpoint0"
        (self.root / "shifted/routes.json").write_text(json.dumps(self.router))
        router = self.root / "shifted/router.go"
        router.write_text(router.read_text().replace("GET", "PUT"))
        self.unknown()

    def test_partial_translation_is_unknown(self):
        self.plan["issues"] = [{"reason": "unsupported"}]
        self.sample()
        self.unknown()

    def test_missing_handler_is_unknown(self):
        self.plan["endpoints"].clear()
        self.sample()
        self.unknown()

    def test_size_limits_apply_before_running_the_local_tool(self):
        self.sample()
        for name in ("_FILE_LIMIT", "_TOTAL_LIMIT"):
            with patch("equivalence.shifter_snapshot." + name, 1):
                self.unknown()
        self.run.assert_not_called()

    def test_duplicate_capture_positions_are_ambiguous(self):
        other = {**self.route, "path": "/items/:name"}
        self.plan["routes"].append(other)
        self.plan["endpoints"].append({"kind": "empty", "status": 204, "route": other})
        self.router["routes"].append({**other, "target": "endpoint1"})
        self.sample()
        report = self.inspect()
        self.assertEqual(report["result"], "unknown")
        self.assertEqual(report["reason"], "ambiguous generated route")
        self.assertEqual(report["routes"], [])

    def test_untrusted_entries_do_not_reach_the_verifier(self):
        self.sample()
        link = self.root / "other"
        link.symlink_to(self.tool)
        self.unknown()
        link.unlink()
        manifest = self.root / "shifter.json"
        manifest.write_bytes(manifest.read_bytes() + b" ")
        self.unknown()
        manifest.unlink()
        self.unknown()
        self.run.assert_not_called()

    def test_editable_project_and_tool_inside_input_are_rejected(self):
        self.sample()
        marker = self.root / "shifter-project.json"
        marker.write_text("{}")
        self.unknown()
        marker.unlink()
        tool = self.root / "tool"
        tool.write_text("must not execute")
        tool.chmod(0o700)
        self.assertEqual(inspect_shifter(self.root, tool)["result"], "unknown")
        self.run.assert_not_called()

    def test_cli_keeps_route_names_private_and_refuses_writing_inside_input(self):
        self.sample()
        report = Path(self.enterContext(TemporaryDirectory())) / "report.json"
        args = [
            "inspect-shifter",
            "--root",
            str(self.root),
            "--shifter",
            str(self.tool),
            "--json",
        ]
        with redirect_stdout(StringIO()) as log:
            self.assertEqual(main([*args, str(report)]), 0)
        self.assertNotIn("items", log.getvalue())
        self.assertEqual(json.loads(report.read_text())["result"], "candidates")
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as caught:
            main([*args, str(self.root / "report.json")])
        self.assertEqual(caught.exception.code, 2)
        self.assertFalse((self.root / "report.json").exists())
        self.run.return_value.returncode = 1
        unknown = report.with_name("unknown.json")
        with redirect_stdout(StringIO()):
            self.assertEqual(main([*args, str(unknown)]), 2)
        self.assertEqual(json.loads(unknown.read_text())["result"], "unknown")

    def test_reverse_target_is_comparable_without_a_runtime_verdict(self):
        report = inspect_shifter(self.root, self.tool, against=self.counterpart())
        self.assertEqual(report["result"], "candidates")
        self.assertEqual(report["differences"], [])
        self.assertEqual(report["target"], "to-go")
        self.assertEqual(report["against"]["target"], "to-rails")
        self.assertEqual(self.run.call_count, 2)

    def test_untrusted_second_input_cannot_authorize_the_first_invocation(self):
        other = self.counterpart()
        tool = other / "tool"
        tool.write_text("do not run")
        tool.chmod(0o700)
        link = Path(self.enterContext(TemporaryDirectory())) / "linked"
        link.hardlink_to(tool)
        for executable in (tool, link):
            report = inspect_shifter(self.root, executable, against=other)
            self.assertEqual(report["result"], "unknown")
            self.assertEqual(report["routes"], [])
        self.run.assert_not_called()

    def test_no_partial_results_when_second_verification_fails(self):
        other = self.counterpart(202)
        self.run.return_value.returncode = 1
        report = inspect_shifter(self.root, self.tool, against=other)
        self.assertEqual(report["result"], "unknown")
        self.assertEqual(report["routes"], [])
        self.assertNotIn("differences", report)

    def test_cli_refuses_second_input_as_output_and_reports_plan_changes(self):
        other = self.counterpart(202)
        args = [
            "inspect-shifter",
            "--root",
            str(self.root),
            "--shifter",
            str(self.tool),
            "--against",
            str(other),
            "--json",
        ]
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            main([*args, str(other / "report.json")])
        self.run.assert_not_called()
        report = Path(self.enterContext(TemporaryDirectory())) / "report.json"
        with redirect_stdout(StringIO()) as log:
            self.assertEqual(main([*args, str(report)]), 1)
        self.assertEqual(log.getvalue(), "plan_difference 1\n")
        raw = report.read_text()
        self.assertNotIn("SELECT", raw)
        self.assertNotIn("things", raw)
        self.assertNotIn("source.rb", raw)
        self.assertEqual(
            json.loads(raw)["differences"],
            [{"pattern": "GET /items/:", "changed": ["response"]}],
        )
