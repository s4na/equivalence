"""Check that file evidence is distinct from complete routes and running the app."""

import json
import shutil
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from equivalence.cli import main
from equivalence.shifter_project import reproduce_project


class ProjectFiles(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.source = self.base / "source"
        self.project = self.base / "out"
        self.tool = Path(sys.executable).resolve()
        (self.source / "web").mkdir(parents=True)
        (self.source / "store").mkdir()
        (self.source / "store/schema.sql").write_text("CREATE TABLE notes(id INTEGER);")
        (self.project / "parts").mkdir(parents=True)
        self.manifest = self.project / "shifter-project.json"
        self.manifest.write_text(
            json.dumps(
                {
                    "target": "to-rails",
                    "application": {"issues": [{"reason": "private"}]},
                }
            )
        )
        (self.project / "parts/example.rb").write_bytes(b"private data")
        self.expected = self.base / "reference"
        shutil.copytree(self.project, self.expected)
        self.run = self.enterContext(
            patch(
                "equivalence.shifter_source.subprocess.run", side_effect=self.regenerate
            )
        )

    def regenerate(self, command, **options):
        self.assertEqual(command[:3], [self.tool, "project", "--partial"])
        self.assertNotEqual(command[-1], self.project)
        self.assertFalse(command[-2].is_relative_to(self.source))
        self.assertTrue(command[-2].is_relative_to(options["cwd"]))
        self.assertIs(options["stdin"], subprocess.DEVNULL)
        shutil.copytree(self.expected, command[-1])
        return subprocess.CompletedProcess(command, 0)

    def check(self, **kw):
        return reproduce_project(self.project, self.tool, source=self.source, **kw)

    def cli(self, *args):
        report = self.base / "report.json"
        with redirect_stdout(StringIO()) as stdout:
            code = main(
                [
                    "reproduce-shifter-project",
                    *args,
                    "--source",
                    str(self.source),
                    "--root",
                    str(self.project),
                    "--shifter",
                    str(self.tool),
                    "--json",
                    str(report),
                ]
            )
        self.assertNotIn("private", stdout.getvalue() + report.read_text())
        return code, stdout.getvalue(), json.loads(report.read_text())

    def test_cli_reports_files_without_claiming_routes(self):
        code, stdout, report = self.cli()
        self.assertEqual((code, stdout), (0, "reproduced 2\n"))
        self.assertEqual(
            set(report),
            {"result", "version", "scope", "files", "target"},
        )
        self.assertFalse(self.run.call_args.args[0][-1].exists())

    def routes(self, *, partial=False, rails=False, issues=False, extra=()):
        ready = {"method": "GET", "path": "/private", "target": "privateReady"}
        endpoint = {"kind": "empty", "status": 204, "route": ready}
        plan = {
            "origin": "rails" if rails else "go",
            "routes": [ready],
            "endpoints": [endpoint],
            "issues": [{"reason": "private"}] if issues or partial else [],
        }
        router = {
            "format": "shifter-routes-v1",
            "routes": [{**ready, "target": "endpoint0"}],
        }
        if partial:
            other = {**ready, "path": "/draft", "target": "privateDraft"}
            plan["routes"].insert(0, other)
            router["routes"].insert(0, {**other, "target": "manual:privateDraft"})
        for index, (method, path) in enumerate(extra, 1):
            route = {**ready, "method": method, "path": path}
            plan["routes"].append(route)
            plan["endpoints"].append({**endpoint, "route": route})
            router["routes"].append({**route, "target": f"endpoint{index}"})
        manifest = {"target": "to-go" if rails else "to-rails", "application": plan}
        for root in (self.project, self.expected):
            (root / "shifter-project.json").write_text(json.dumps(manifest))
            table = root / "shifted" if rails else root
            table.mkdir(exist_ok=True)
            (table / "routes.json").write_text(json.dumps(router))

    def test_manual_route_before_generated_endpoint_counts_as_incomplete(self):
        self.routes(partial=True)
        self.assertEqual(self.check()["result"], "reproduced")
        code, stdout, report = self.cli("--require-endpoints")
        self.assertEqual((code, stdout), (2, "unknown 3 endpoints 1/2\n"))
        self.assertEqual(
            report["coverage"], {"routes": 2, "endpoints": 1, "manual": 1, "issues": 1}
        )

    def test_complete_projects_pass_in_both_directions(self):
        self.routes()
        code, stdout, report = self.cli("--require-endpoints")
        self.assertEqual((code, stdout), (0, "reproduced 3 endpoints 1/1\n"))
        self.assertEqual(report["coverage"]["manual"], 0)
        self.routes(rails=True)
        self.assertEqual(
            self.check(require_endpoints=True, ruby=self.tool)["result"], "reproduced"
        )

    def test_unresolved_registration_can_be_absent_from_both_tables(self):
        self.routes(issues=True)
        result = self.check(require_endpoints=True)
        self.assertEqual(result["result"], "unknown")
        self.assertEqual(result["coverage"]["issues"], 1)
        self.assertEqual(result["coverage"]["manual"], 0)

    def test_repeated_patterns_count_all_registrations_including_manual_slots(self):
        self.routes(
            partial=True,
            extra=(
                ("GET", "/draft"),
                ("POST", "/private"),
                ("GET", "/private"),
                ("GET", "/draft"),
            ),
        )
        code, stdout, report = self.cli("--require-endpoints")
        self.assertEqual(code, 2)
        self.assertEqual(
            stdout,
            "unknown 3 endpoints 5/6 manual 1 ambiguous_patterns 2 ambiguous_routes 5\n",
        )
        self.assertEqual(
            report["coverage"],
            {
                "routes": 6,
                "endpoints": 5,
                "manual": 1,
                "issues": 1,
                "ambiguous_patterns": 2,
                "ambiguous_routes": 5,
            },
        )

    def test_renamed_captures_are_ambiguous_even_when_all_handlers_exist(self):
        self.routes(
            rails=True, extra=(("GET", "/private/:id"), ("GET", "/private/:name"))
        )
        code, stdout, report = self.cli("--require-endpoints", "--ruby", str(self.tool))
        self.assertEqual(code, 2)
        self.assertEqual(
            stdout,
            "unknown 3 endpoints 3/3 manual 0 ambiguous_patterns 1 ambiguous_routes 2\n",
        )
        self.assertEqual(report["reason"], "ambiguous generated route")
        self.assertEqual(self.check(ruby=self.tool)["result"], "reproduced")

    def test_inconsistent_entry_after_repeated_pattern_suppresses_counts(self):
        self.routes(extra=(("GET", "/private"), ("GET", "/last")))
        for root in (self.project, self.expected):
            table = root / "routes.json"
            router = json.loads(table.read_text())
            router["routes"][-1]["target"] = "endpoint1"
            table.write_text(json.dumps(router))
        code, stdout, report = self.cli("--require-endpoints")
        self.assertEqual((code, stdout), (2, "unknown 3\n"))
        self.assertNotIn("coverage", report)

    def test_no_counts_before_reproduction_or_for_inconsistent_bindings(self):
        self.routes()
        (self.project / "routes.json").write_text("{}")
        result = self.check(require_endpoints=True)
        self.assertEqual(result["result"], "unknown")
        self.assertNotIn("files", result)
        self.assertNotIn("coverage", result)
        for root in (self.project, self.expected):
            table = root / "routes.json"
            table.write_text(
                json.dumps(
                    {
                        "format": "shifter-routes-v1",
                        "routes": [
                            {"method": "GET", "path": "/private", "target": "endpoint1"}
                        ],
                    }
                )
            )
        result = self.check(require_endpoints=True)
        self.assertEqual(result["result"], "unknown")
        self.assertEqual(result["files"], 3)
        self.assertNotIn("coverage", result)

    def test_go_inputs_keep_module_layout(self):
        result = self.check(
            package="web",
            sql_root="store",
            schema="store/schema.sql",
            table="Routes",
            ruby=self.tool,
        )
        self.assertEqual(result["result"], "reproduced")
        command = self.run.call_args.args[0]
        root = command[-2].parent
        self.assertEqual(
            command[3:-1],
            [
                "--sql-root",
                root / "store",
                "--schema",
                root / "store/schema.sql",
                "--table",
                "Routes",
                "to-rails",
                root / "web",
            ],
        )

    def test_bad_options_and_generated_sources_stop_before_execution(self):
        for opts in (
            {"package": "../web"},
            {"sql_root": self.source},
            {"table": "-flag"},
            {"schema": "store/schema.sql"},
            {"ruby": self.tool, "schema": "web"},
        ):
            self.assertEqual(self.check(**opts)["result"], "unknown")
        (self.source / "web/shifter-project.json").write_text("{}")
        self.assertEqual(self.check(package="web")["result"], "unknown")
        self.manifest.write_text('{"target":"to-go"}')
        self.assertEqual(self.check()["result"], "unknown")
        self.assertEqual(self.check(ruby=self.tool, package="web")["result"], "unknown")
        self.run.assert_not_called()

    def test_every_file_and_directory_counts(self):
        file = self.project / "parts/example.rb"
        file.write_bytes(b"edited value")
        self.assertEqual(self.check()["result"], "unknown")
        file.unlink()
        self.assertEqual(self.check()["result"], "unknown")
        file.write_bytes(b"private data")
        (self.project / "extra").mkdir()
        self.assertEqual(self.check()["result"], "unknown")

    def test_untrusted_replacement_and_failing_generator_are_unknown(self):
        (self.expected / "parts/example.rb").unlink()
        (self.expected / "parts/example.rb").symlink_to(
            self.project / "parts/example.rb"
        )

        def rebuild(command, **options):
            shutil.copytree(self.expected, command[-1], symlinks=True)
            return subprocess.CompletedProcess(command, 0)

        self.run.side_effect = rebuild
        self.assertEqual(self.check()["result"], "unknown")
        self.run.side_effect = subprocess.TimeoutExpired("private", 30)
        self.assertNotIn("private", json.dumps(self.check()))
