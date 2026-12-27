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

    def routes(
        self,
        *,
        partial=False,
        rails=False,
        issues=False,
        extra=(),
        manual=(),
        flows=None,
    ):
        ready = {"method": "GET", "path": "/private", "target": "privateReady"}
        endpoint = {"kind": "empty", "status": 204, "route": ready}
        plan = {
            "origin": "rails" if rails else "go",
            "routes": [ready],
            "endpoints": [endpoint],
            "issues": [{"reason": "private"}] if issues or partial or manual else [],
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
        for method, path, target in manual:
            route = {"method": method, "path": path, "target": target}
            plan["routes"].append(route)
            router["routes"].append({**route, "target": f"manual:{target}"})
        manifest = {"target": "to-go" if rails else "to-rails", "application": plan}
        if flows is not None:
            manifest["parts"] = {
                "flows": {"converted": len(flows), "report": {"flows": flows}}
            }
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

    def test_go_flow_counts_only_after_reproduction_and_only_on_request(self):
        draft = ["GET", "/draft", "privateDraft"]
        self.routes(
            partial=True,
            manual=[["POST", "/draft", "privateDraft"]],
            flows=[{"binding": draft}],
        )
        self.assertNotIn("coverage", self.check())
        code, stdout, report = self.cli("--require-endpoints")
        self.assertEqual(code, 2)
        self.assertEqual(stdout, "unknown 3 endpoints 1/3 flow_routes 1 remaining 1\n")
        self.assertEqual(
            report["coverage"],
            {
                "routes": 3,
                "endpoints": 1,
                "manual": 2,
                "issues": 1,
                "flow_routes": 1,
                "remaining": 1,
            },
        )
        self.manifest.write_text(self.manifest.read_text().replace("/draft", "/other"))
        self.assertNotIn("coverage", self.check(require_endpoints=True))

    def test_rails_flow_counts_each_registered_route_without_promoting_it(self):
        routes = [["GET", "/first", "private#show"], ["POST", "/last", "private#show"]]
        self.routes(rails=True, manual=routes, flows=[{"bindings": routes}])
        code, stdout, report = self.cli("--require-endpoints", "--ruby", str(self.tool))
        self.assertEqual(code, 2)
        self.assertEqual(stdout, "unknown 3 endpoints 1/3 flow_routes 2 remaining 0\n")
        self.assertEqual(report["coverage"]["manual"], 2)

    def test_empty_flow_report_leaves_every_manual_route_unmatched(self):
        self.routes(partial=True, flows=[])
        result = self.check(require_endpoints=True)
        self.assertEqual(result["result"], "unknown")
        self.assertEqual(result["coverage"]["flow_routes"], 0)
        self.assertEqual(result["coverage"]["remaining"], 1)

    def test_only_unique_flow_claims_for_exact_manual_registrations_count(self):
        other = ["GET", "/draft/:id", "privateA"]
        valid = ["GET", "/other", "privateB"]
        for claims in (
            [other, other],
            [["GET", "/draft/:name", "privateA"]],
            [["GET", "/draft/:id", "privateB"]],
            [["POST", "/draft/:id", "privateA"]],
            [["GET", "/draft/:id", "manual:privateA"]],
        ):
            with self.subTest(claims=claims):
                self.routes(
                    manual=[other, valid],
                    flows=[{"binding": value} for value in [valid, *claims]],
                )
                result = self.check(require_endpoints=True)
                self.assertEqual(result["reason"], "unresolved partial flow bindings")
                self.assertEqual(result["coverage"]["flow_routes"], 1)
                self.assertEqual(result["coverage"]["remaining"], 1)

    def test_repeated_patterns_exclude_even_exact_matches_from_flow_counts(self):
        first = ["GET", "/draft/:id", "privateA"]
        second = ["GET", "/draft/:name", "privateB"]
        third = ["GET", "/other", "privateC"]
        self.routes(
            rails=True,
            manual=[first, second, third],
            flows=[{"bindings": [first, second, third]}],
        )
        report = self.check(require_endpoints=True, ruby=self.tool)
        self.assertEqual(report["reason"], "ambiguous generated route")
        self.assertEqual(report["coverage"]["flow_routes"], 1)
        self.assertEqual(report["coverage"]["remaining"], 2)
        self.assertEqual(report["coverage"]["ambiguous_routes"], 2)

    def test_inconsistent_flow_claims_prevent_success_even_with_all_endpoints(self):
        for claim in (["GET", "/private", "privateReady"], ["GET", "/lost", "private"]):
            self.routes(flows=[{"binding": claim}])
            result = self.check(require_endpoints=True)
            self.assertEqual(result["result"], "unknown")
            self.assertEqual(result["coverage"]["flow_routes"], 0)
            self.assertNotIn("private", json.dumps(result))

    def test_inconsistent_number_of_declared_plans_is_unknown(self):
        self.routes(
            partial=True, flows=[{"binding": ["GET", "/draft", "privateDraft"]}]
        )
        for root in (self.project, self.expected):
            file = root / "shifter-project.json"
            manifest = json.loads(file.read_text())
            manifest["parts"]["flows"]["converted"] = 0
            file.write_text(json.dumps(manifest))
        result = self.check(require_endpoints=True)
        self.assertEqual(result["result"], "unknown")
        self.assertNotIn("coverage", result)

    def test_malformed_flow_reports_never_supply_partial_counts(self):
        valid = ["GET", "/draft", "privateDraft"]
        for rails, flows in [
            (False, {}),
            (False, [None]),
            (False, [{"bindings": [valid]}]),
            (False, [{"binding": [*valid, 1]}]),
            (True, [{"binding": valid}]),
            (True, [{"bindings": []}]),
            (True, [{"bindings": [valid, ["GET", "/draft", {}]]}]),
            (True, [{"bindings": [valid], "binding": valid}]),
        ]:
            with self.subTest(rails=rails, flows=flows):
                self.routes(rails=rails, flows=flows)
                result = self.check(require_endpoints=True, ruby=self.tool)
                self.assertEqual(result["result"], "unknown")
                self.assertNotIn("coverage", result)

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
