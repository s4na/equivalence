"""Reproduce a native output tree without trusting route names or booting it."""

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
from equivalence.schema_ddl import GUARD
from equivalence.shifter_native import reproduce_native


class NativeFiles(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.source = self.base / "rails"
        self.root = self.base / "output"
        self.reference = self.base / "reference"
        self.tool = Path(sys.executable).resolve()
        (self.source / "config").mkdir(parents=True)
        (self.source / "config/routes.rb").write_text('raise "private"')
        (self.root / "shifted").mkdir(parents=True)
        for filename in (
            "actions.go",
            "main.go",
            "mysql.go",
            "go.mod",
            "go.sum",
            "shifted/router.go",
        ):
            (self.root / filename).write_text("private example")
        self.manifest = self.root / "shifter-native.json"
        self.info = {"format": "shifter-native-v1", "target": "to-go", "routes": 2}
        self.manifest.write_text(json.dumps(self.info))
        self.table = self.root / "shifted/routes.json"
        route = {"method": "GET", "path": "/private/:id", "target": "private#read"}
        self.routes = {
            "format": "shifter-routes-v1",
            "routes": [route, {**route, "method": "PATCH"}],
            "issues": [],
        }
        self.table.write_text(json.dumps(self.routes))
        shutil.copytree(self.root, self.reference)
        self.run = self.enterContext(
            patch("equivalence.shifter_source.subprocess.run", side_effect=self.rebuild)
        )

    def rebuild(self, command, **opts):
        self.assertEqual(command[:3], [self.tool, "native", "to-go"])
        copied, fresh = command[3:]
        self.assertNotEqual(copied, self.source)
        self.assertTrue(copied.is_relative_to(opts["cwd"]))
        self.assertEqual((copied / "config/routes.rb").read_text(), 'raise "private"')
        self.assertFalse(fresh.exists())
        self.assertTrue(fresh.is_relative_to(opts["cwd"]))
        self.assertEqual((Path(opts["env"]["PATH"]) / "ruby").resolve(), self.tool)
        self.assertEqual(set(opts["env"]), {"PATH", "TMPDIR", "LC_ALL"})
        self.assertIs(opts["stdin"], subprocess.DEVNULL)
        self.assertIs(opts["stdout"], subprocess.DEVNULL)
        self.assertIs(opts["stderr"], subprocess.DEVNULL)
        self.assertEqual(opts["timeout"], 30)
        shutil.copytree(self.reference, fresh, symlinks=True)
        return subprocess.CompletedProcess(command, 0)

    def check(self):
        return reproduce_native(
            self.root, self.tool, source=self.source, ruby=self.tool
        )

    def cli(self):
        path = self.base / "report.json"
        with redirect_stdout(StringIO()) as stdout:
            status = main(
                [
                    "reproduce-shifter-native",
                    "--root",
                    str(self.root),
                    "--source",
                    str(self.source),
                    "--shifter",
                    str(self.tool),
                    "--ruby",
                    str(self.tool),
                    "--json",
                    str(path),
                ]
            )
        self.assertNotIn("private", path.read_text() + stdout.getvalue())
        self.assertEqual(path.stat().st_mode & 0o077, 0)
        return status, stdout.getvalue(), json.loads(path.read_text())

    def test_counts_only_after_reproducing_the_entire_tree(self):
        code, text, report = self.cli()
        self.assertEqual((code, text), (0, "reproduced 8 routes 2\n"))
        self.assertEqual(
            set(report), {"version", "scope", "result", "files", "routes", "target"}
        )
        self.assertEqual(
            (report["files"], report["routes"], report["target"]), (8, 2, "to-go")
        )
        self.assertIn("unverified", report["scope"])
        self.assertFalse(self.run.call_args.kwargs["cwd"].exists())

    def test_schema_gaps_survive_reproduction(self):
        (self.source / "db").mkdir()
        (self.source / "db/schema.rb").write_text(
            "ActiveRecord::Schema.define do\n create_table :samples do |t|\n t.json :payload\n end\nend"
        )

        def check():
            report = reproduce_native(
                self.root,
                self.tool,
                source=self.source,
                ruby=self.tool,
                audit_gaps=True,
            )
            self.assertEqual(report["result"], "unknown")
            self.assertEqual(report["gaps"]["untested"], [1, 2])
            self.assertEqual(report["gaps"]["unresolved_handlers"], [1, 2])
            self.assertIn("schema", report["gaps"])
            return report["gaps"]["schema"]

        self.assertEqual(check(), {"unavailable": True})
        for column, expected in [("", 1), (',\n  "payload" JSON', 0)]:
            for directory in (self.root, self.reference):
                (directory / "schema.sql").write_text(
                    GUARD
                    + 'CREATE TABLE "samples" (\n  "id" INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL'
                    + column
                    + "\n);\nCOMMIT;\n"
                )
            self.assertEqual(check()["columns"], expected)

    def test_production_is_read_from_the_router_only(self):
        self.routes["production"] = True
        self.table.write_text(json.dumps(self.routes))
        shutil.copyfile(self.table, self.reference / "shifted/routes.json")

        def regenerate(command, **opts):
            self.assertEqual(command[1:-2], ["native", "--production", "to-go"])
            self.assertFalse(opts.get("shell"))
            shutil.copytree(self.reference, command[-1])
            return subprocess.CompletedProcess(command, 0)

        self.run.side_effect = regenerate
        self.assertEqual(self.check()["result"], "reproduced")
        self.manifest.write_text(json.dumps({**self.info, "production": True}))
        self.assertEqual(self.check()["result"], "unknown")
        self.manifest.write_text(json.dumps({**self.info, "target": "to-rails"}))
        self.table.rename(self.root / "routes.json")
        self.assertEqual(self.check()["result"], "unknown")
        self.run.assert_called_once()

    def test_edited_output_is_unknown_without_counts(self):
        (self.root / "actions.go").write_text("different data!")
        code, text, report = self.cli()
        self.assertEqual((code, text), (2, "unknown 0\n"))
        self.assertNotIn("files", report)
        self.assertNotIn("routes", report)

    def test_extra_directory_missing_file_and_replacement_symlink(self):
        extra = self.root / "empty"
        extra.mkdir()
        self.assertEqual(self.check()["result"], "unknown")
        extra.rmdir()
        code = self.reference / "shifted/router.go"
        code.unlink()
        self.assertEqual(self.check()["result"], "unknown")
        code.symlink_to(self.root / "shifted/router.go")
        self.assertEqual(self.check()["result"], "unknown")

    def test_invalid_manifests_stop_before_running_the_tool(self):
        for changes in [
            {"format": "private"},
            {"all_functions": True},
            {"target": "private"},
            {"routes": 0},
            {"routes": True},
            {"routes": 2.0},
            {"routes": 4097},
            {"routes": 1},
            {"extra": "private"},
        ]:
            with self.subTest(changes):
                self.manifest.write_text(json.dumps({**self.info, **changes}))
                self.assertEqual(self.check()["result"], "unknown")
        self.manifest.write_text(json.dumps(self.info)[:-1] + ', "routes": 2}')
        self.assertEqual(self.check()["result"], "unknown")
        self.run.assert_not_called()

    def test_inconsistent_route_tables_stop_before_regeneration(self):
        first, second = self.routes["routes"]
        for changes in [
            {"format": "unknown"},
            {"production": 1},
            {"production": False},
            {"issues": [{"reason": "private"}]},
            {"routes": [first, first]},
            {"routes": [None, second]},
            {"routes": [{**first, "method": "UNKNOWN"}, second]},
            {"routes": [{**first, "path": "relative"}, second]},
            {"routes": [{**first, "target": ""}, second]},
        ]:
            with self.subTest(changes):
                self.table.write_text(json.dumps({**self.routes, **changes}))
                self.assertEqual(self.check()["result"], "unknown")
        self.run.assert_not_called()

    def test_reject_generated_sources_mixed_bundles_and_untrusted_inputs(self):
        for root in (self.source, self.root):
            for name in ("shifter-project.json", "shifter.json"):
                marker = root / name
                marker.write_text("{}")
                self.assertEqual(self.check()["result"], "unknown")
                marker.unlink()
        marker = self.source / "shifter-native.json"
        marker.write_text("{}")
        self.assertEqual(self.check()["result"], "unknown")
        marker.unlink()
        self.assertEqual(
            reproduce_native(self.root, self.tool, source=self.source)["result"],
            "unknown",
        )
        (self.source / "link").symlink_to(self.tool)
        self.assertEqual(self.check()["result"], "unknown")
        self.run.assert_not_called()

    def test_generator_failure_does_not_include_input_or_diagnostics(self):
        self.run.side_effect = [
            subprocess.TimeoutExpired("private", 30),
            subprocess.CompletedProcess([], 1, stderr=b"private"),
        ]
        for _ in range(2):
            result = self.check()
            self.assertEqual(result["result"], "unknown")
            self.assertNotIn("private", json.dumps(result))
            self.assertNotIn("routes", result)

    def test_rails_output_requires_no_ruby_process(self):
        # A native Rails server stores the router report at the root.
        shutil.rmtree(self.source / "config")
        (self.source / "main.go").write_text("package main")
        for root in (self.root, self.reference):
            (root / "shifter-native.json").write_text(
                json.dumps({**self.info, "target": "to-rails"})
            )
            (root / "shifted/routes.json").rename(root / "routes.json")
            shutil.rmtree(root / "shifted")
            for file in root.glob("*.go"):
                file.unlink()
            for file in ["go.mod", "go.sum"]:
                (root / file).unlink()
            (root / "config").mkdir()
            (root / "config/routes.rb").write_text('raise "private"')

        def regenerate(command, **opts):
            self.assertEqual(command[:3], [self.tool, "native", "to-rails"])
            self.assertEqual((command[3] / "main.go").read_text(), "package main")
            shutil.copytree(self.reference, command[4])
            return subprocess.CompletedProcess(command, 0)

        self.run.side_effect = regenerate
        result = reproduce_native(self.root, self.tool, source=self.source)
        self.assertEqual(result["result"], "reproduced")
        self.assertEqual(result["target"], "to-rails")
        self.assertEqual(result["routes"], 2)
        self.assertEqual(result["files"], 3)
        (self.root / "config/routes.rb").write_text("")
        result = reproduce_native(self.root, self.tool, source=self.source)
        self.assertEqual(result["result"], "unknown")
        self.assertNotIn("routes", result)
