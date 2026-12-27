"""A reproducible deletion must still need review."""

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


class GapAudit(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.project = self.base / "app"
        self.input = self.base / "input"
        self.tool = Path(sys.executable).resolve()
        self.input.mkdir()
        self.project.mkdir()
        (self.project / "config").mkdir()
        self.go = self.input / "service.go"
        self.go.write_text(
            'package site\nfunc register(){http.HandleFunc("GET /private",handler)}'
        )
        self.rb = self.project / "config/routes.rb"
        self.rb.write_text(
            'Rails.application.routes.draw do\n get "/private", to: "items#show"\nend'
        )
        self.route = {
            "method": "GET",
            "path": "/private",
            "target": "serve",
            "path_style": "go",
        }
        self.plan = {
            "origin": "go",
            "routes": [self.route],
            "endpoints": [{"route": self.route, "kind": "empty", "status": 204}],
            "issues": [],
        }
        self.router = {
            "format": "shifter-routes-v1",
            "issues": [],
            "routes": [{**self.route, "target": "endpoint0"}],
        }
        self.parts = {"records": {"issues": 0}}
        self.record = {
            "profile": "http+state",
            "initial": "a" * 64,
            "scope": {"bins": ["id"]},
            "state": {},
            "request": {"method": "GET", "path": "/private"},
            "http": {"status": 204, "body": ""},
        }
        self.bundle = {
            "source": {"hit": self.record},
            "generated": {"hit": self.record},
            "contracts": {"hit": {"status": 204, "body": ""}},
        }
        self.evidence = self.base / "seen.json"
        self.evidence.write_text(json.dumps(self.bundle))
        self.enterContext(
            patch("equivalence.shifter_source.subprocess.run", side_effect=self.rebuild)
        )

    def rebuild(self, command, **options):
        shutil.copytree(self.project, command[-1])
        return subprocess.CompletedProcess(command, 0)

    def run_audit(self, *, native=False, cases=True):
        command = "reproduce-shifter-native" if native else "reproduce-shifter-project"
        if native:
            self.router["routes"] = [self.route]
            files = {
                "shifter-native.json": {
                    "format": "shifter-native-v1",
                    "target": "to-rails",
                    "routes": 1,
                }
            }
        else:
            files = {
                "shifter-project.json": {
                    "target": "to-rails",
                    "application": self.plan,
                    "parts": self.parts,
                }
            }
        for name, value in {**files, "routes.json": self.router}.items():
            (self.project / name).write_text(json.dumps(value))
        dest = self.base / "report.json"
        args = ["--evidence", str(self.evidence)] if cases else ["--audit-gaps"]
        with redirect_stdout(StringIO()) as stdout:
            code = main(
                [
                    command,
                    "--source",
                    str(self.input),
                    "--shifter",
                    str(self.tool),
                    "--root",
                    str(self.project),
                    "--json",
                    str(dest),
                    *args,
                ]
            )
        output = dest.read_text()
        self.assertNotIn("private", stdout.getvalue() + output)
        dest.unlink()
        data = json.loads(output)
        self.assertEqual(code, 0 if data["result"] == "reproduced" else 2)
        return data

    def test_same_operation_observed_on_both_sides(self):
        result = self.run_audit()
        self.assertEqual(result["result"], "reproduced", result)
        self.assertEqual(result["gaps"]["untested"], [])

    def test_no_recording_is_not_a_test(self):
        result = self.run_audit(cases=False)
        self.assertEqual(result["result"], "unknown")
        self.assertEqual(result["gaps"]["untested"], [1])

    def test_consistent_missing_source_declaration(self):
        self.go.write_text(
            self.go.read_text()
            + '\nfunc extra(){http.HandleFunc("GET /unreported",lost)}'
        )
        result = self.run_audit()
        self.assertEqual(result["result"], "unknown")
        self.assertEqual(result["gaps"]["source"]["extra"], 1)

    def test_missing_generated_route_despite_matching_files(self):
        self.rb.write_text("Rails.application.routes.draw do\nend")
        result = self.run_audit(native=True)
        self.assertEqual(result["result"], "unknown")
        self.assertEqual(result["gaps"]["generated"]["absent"], [1])

    def test_unimplemented_flow_is_not_a_handler(self):
        self.plan.update(endpoints=[], issues=[{"reason": "private"}])
        self.parts["flows"] = {
            "issues": 0,
            "report": {"flows": [{"binding": ["GET", "/private", "serve"]}]},
        }
        self.router["routes"][0]["target"] = "manual:serve"
        result = self.run_audit()
        self.assertEqual(result["result"], "unknown")
        self.assertEqual(result["coverage"]["remaining"], 0)
        self.assertEqual(result["gaps"]["unimplemented"], [1])

    def test_native_routes_need_cases_too(self):
        self.assertEqual(
            self.run_audit(native=True, cases=False)["gaps"]["untested"], [1]
        )
        self.assertEqual(self.run_audit(native=True)["result"], "reproduced")

    def test_component_issue_blocks_clean_coverage(self):
        self.parts["records"]["issues"] = 1
        result = self.run_audit()
        self.assertEqual(result["result"], "unknown")
        self.assertEqual(result["gaps"]["component_issues"], 1)

    def test_unresolved_registration_never_proves_complete(self):
        self.go.write_text(
            self.go.read_text() + "\nfunc extra(){http.HandleFunc(choose(),lost)}"
        )
        result = self.run_audit()
        self.assertEqual(result["result"], "unknown")
        self.assertEqual(result["gaps"]["source"]["unresolved"], 1)

    def test_invalid_or_duplicate_observations(self):
        for value in ("null", '{"a":0,"a":1}', "[]"):
            self.evidence.write_text(value)
            self.assertEqual(self.run_audit()["result"], "unknown")
        self.evidence.unlink()
        self.evidence.symlink_to(self.rb)
        self.assertEqual(self.run_audit()["result"], "unknown")
