"""Replay one Go entry package against the complete module snapshot."""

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

from test_shifter_rails_delivery import native_rails_fixture

from equivalence.cli import main
from equivalence.shifter_native import reproduce_native


class ModuleReplay(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.tool = Path(sys.executable).resolve()
        self.root = self.base / "output"
        self.source = self.base / "module"
        self.entry = self.source / "cmd" / "ink"
        self.entry.mkdir(parents=True)
        self.mod = self.source / "go.mod"
        self.mod.write_text("module example.org/paint\ngo 1.22\n")
        (self.entry / "entry.go").write_text(
            'package ink\nfunc routes(){http.HandleFunc("GET /private",serve)}\n'
            "func serve(w http.ResponseWriter, r *http.Request){w.WriteHeader(204)}"
        )
        (self.source / "other.go").write_text(
            'package other\nfunc register(){http.HandleFunc("GET /other",serve)}'
        )
        (self.source / "color").mkdir()
        (self.source / "color" / "blend.go").write_text("package color")
        self.root.mkdir()
        native_rails_fixture(self.root)
        self.manifest = self.root / "shifter-native.json"
        self.manifest.write_text(
            json.dumps(
                {"format": "shifter-native-v1", "target": "to-rails", "routes": 1}
            )
        )
        route = {"method": "GET", "path": "/private", "target": "serve"}
        (self.root / "routes.json").write_text(
            json.dumps({"format": "shifter-routes-v1", "routes": [route], "issues": []})
        )
        self.runner = self.enterContext(
            patch("equivalence.shifter_source.subprocess.run", side_effect=self.rebuild)
        )

    def rebuild(self, command, **opts):
        snapshot, fresh = command[-2:]
        self.assertTrue(snapshot.is_relative_to(opts["cwd"]))
        self.assertNotEqual(snapshot, self.source)
        self.assertTrue((snapshot / "go.mod").is_file())
        self.assertTrue((snapshot / "color/blend.go").is_file())
        shutil.copytree(self.root, fresh)
        return subprocess.CompletedProcess(command, 0)

    def check(self, package):
        return reproduce_native(
            self.root, self.tool, source=self.source, package=package, ruby=self.tool
        )

    def test_cli_replays_module_but_only_counts_the_selected_routes(self):
        report = self.base / "report.json"
        with redirect_stdout(StringIO()) as stdout:
            code = main(
                [
                    "reproduce-shifter-native",
                    "--source",
                    str(self.source),
                    "--package",
                    "cmd/ink",
                    "--root",
                    str(self.root),
                    "--shifter",
                    str(self.tool),
                    "--audit-gaps",
                    "--json",
                    str(report),
                ]
            )
        self.assertEqual(code, 2)
        self.assertEqual(
            self.runner.call_args.args[0][1:-2],
            ["native", "--package", "cmd/ink", "to-rails"],
        )
        result = json.loads(report.read_text())
        self.assertFalse(any(result["gaps"]["source"].values()))
        self.assertFalse(any(result["gaps"]["declarations"].values()))
        self.assertEqual(result["gaps"]["untested"], [1])
        self.assertNotIn("cmd/ink", report.read_text() + stdout.getvalue())

    def test_all_functions_requires_an_explicit_boolean(self):
        info = json.loads(self.manifest.read_text())
        for flag in (False, 1, "true", None):
            with self.subTest(flag=flag):
                self.manifest.write_text(json.dumps({**info, "all_functions": flag}))
                self.assertEqual(self.check("cmd/ink")["result"], "unknown")
        self.runner.assert_not_called()
        self.manifest.write_text(json.dumps({**info, "all_functions": True}))
        self.assertEqual(self.check("cmd/ink")["result"], "reproduced")
        self.assertEqual(
            self.runner.call_args.args[0][1:-2],
            ["native", "--all-functions", "--package", "cmd/ink", "to-rails"],
        )
        self.assertEqual(self.check(None)["result"], "reproduced")
        self.assertEqual(
            self.runner.call_args.args[0][1:-2],
            ["native", "--all-functions", "to-rails"],
        )

    def test_root_package_is_an_explicit_selection(self):
        self.assertEqual(self.check(".")["result"], "reproduced")
        self.assertEqual(
            self.runner.call_args.args[0][1:-2],
            ["native", "--package", ".", "to-rails"],
        )

    def test_untrusted_names_do_not_reach_the_command(self):
        for name in ("--private", "vendor", "private.", "  private"):
            (self.source / name).mkdir()
        for name in (
            "",
            "--private",
            "vendor",
            "private.",
            "  private",
            "cmd/../cmd/ink",
            "cmd/ink/",
            "./cmd/ink",
            "cmd//ink",
            "cmd\\ink",
            str(self.entry),
            "missing/private",
            "cmd/ink/entry.go",
        ):
            with self.subTest(name=name):
                result = self.check(name)
                self.assertEqual(result["result"], "unknown")
                self.assertNotIn("private", str(result))
        self.runner.assert_not_called()

    def test_nested_module_or_generated_package_is_not_original_source(self):
        for directory in (self.entry, self.entry.parent):
            for marker in (
                "go.mod",
                "shifter-native.json",
                "shifter-project.json",
                "shifter.json",
            ):
                with self.subTest(marker=marker):
                    file = directory / marker
                    file.touch()
                    self.assertEqual(self.check("cmd/ink")["result"], "unknown")
                    file.unlink()
        self.runner.assert_not_called()

    def test_module_declaration_required(self):
        (self.source / "go.mod").unlink()
        self.assertEqual(self.check("cmd/ink")["result"], "unknown")
        self.runner.assert_not_called()

    def test_serve_mux_uses_the_declared_go_version(self):
        self.mod.write_text(
            "// go 1.19\r\nmodule example.org/paint\r\n"
            "go\t1.24.1 // godebug httpmuxgo121=1\r\n"
            "require (\n example.org/colors v1.0.0 // indirect\n)\n"
        )
        self.assertEqual(self.check("cmd/ink")["result"], "reproduced")

    def test_unverified_router_semantics_stop_before_regeneration(self):
        for directive in (
            "",
            "// go 1.23",
            "go 1.21.8",
            "go 1.9",
            "go 1.22\ngo 1.22",
            "go 1.22.0.1",
            'go "1.22"',
            "go 1.22\ngodebug default=go1.21",
            "go 1.23\ngodebug httpmuxgo121=1",
            "go 1.24\ngodebug (\n httpmuxgo121=1\n)",
            'go 1.23\nrequire "example.org/private" v1.2.3',
            "go 1.23\n/* private */",
            "require (\n go 1.22\n)",
            "go 1.22\nrequire (",
        ):
            with self.subTest(directive=directive):
                self.mod.write_text("module example.org/private\n" + directive + "\n")
                report = self.check("cmd/ink")
                self.assertEqual(report["result"], "unknown")
                self.assertNotIn("private", str(report))
        self.runner.assert_not_called()

    def test_cannot_pass_a_go_package_for_rails_input(self):
        self.manifest.write_text(self.manifest.read_text().replace("to-rails", "to-go"))
        (self.root / "shifted").mkdir()
        (self.root / "routes.json").rename(self.root / "shifted/routes.json")
        self.assertEqual(self.check("cmd/ink")["result"], "unknown")
        self.runner.assert_not_called()
