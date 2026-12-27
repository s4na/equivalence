"""Verify complete generated projects against disposable synthetic sources."""

import json
import shutil
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from equivalence.cli import main
from equivalence.model import Unsupported
from equivalence.shifter import inspect_shifter
from equivalence.shifter_snapshot import snapshots
from equivalence.shifter_source import reproduce


class OriginalSource(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.source = self.root / "source"
        self.output = self.root / "output"
        self.tool = Path(sys.executable).resolve()
        self.source.mkdir()
        (self.output / "config").mkdir(parents=True)
        (self.source / "entry.go").write_text(
            'package main\nfunc main() { http.HandleFunc("GET /ping", ping) }\n'
        )
        (self.output / "config/routes.rb").write_text(
            'Rails.application.routes.draw do\n get "/ping", to: target\nend'
        )
        route = {"method": "GET", "path": "/ping", "target": "ping"}
        plan = {
            "origin": "go",
            "issues": [],
            "routes": [route],
            "endpoints": [{"route": route, "kind": "empty", "status": 204}],
        }
        self.project = {
            "target": "to-rails",
            "application": plan,
            "parts": {"queries": {"issues": 0}},
        }
        self.write_manifest()
        table = {
            "format": "shifter-routes-v1",
            "routes": [{**route, "target": "endpoint0"}],
        }
        (self.output / "routes.json").write_text(json.dumps(table))
        self.expected = self.root / "reference"
        shutil.copytree(self.output, self.expected)
        self.run = self.enterContext(
            patch(
                "equivalence.shifter_source.subprocess.run", side_effect=self.regenerate
            )
        )

    def write_manifest(self):
        (self.output / "shifter-project.json").write_text(json.dumps(self.project))

    def regenerate(self, command, **options):
        self.assertEqual(command[:3], [self.tool, "project", "to-rails"])
        self.assertNotEqual(command[3], self.source)
        self.assertNotEqual(command[4], self.output)
        shutil.copytree(self.expected, command[4])
        return subprocess.CompletedProcess([], 0)

    def inspect(self):
        return inspect_shifter(self.output, self.tool, source=self.source)

    def test_source_required_and_nested_go_packages_are_separate(self):
        self.assertEqual(inspect_shifter(self.output, self.tool)["result"], "unknown")
        self.run.assert_not_called()
        sub = self.source / "other"
        sub.mkdir()
        (sub / "entry.go").write_text((self.source / "entry.go").read_text())
        result = self.inspect()
        self.assertTrue(result["reproduced_from_source"])
        self.assertEqual(result["result"], "candidates")
        self.assertEqual(len(result["routes"]), 1)
        self.assertFalse(self.run.call_args.args[0][4].exists())

    def test_edited_missing_and_extra_files_invalidate_the_whole_project(self):
        extra = self.output / "extra"
        extra.write_text("edited")
        self.assertEqual(self.inspect()["result"], "unknown")
        extra.unlink()
        part = self.output / "library.rb"
        part.write_text("updated")
        (self.expected / "library.rb").write_text("initial")
        self.assertEqual(self.inspect()["result"], "unknown")
        part.unlink()
        self.assertEqual(self.inspect()["result"], "unknown")

    def test_independent_source_inventory_must_agree(self):
        (self.source / "entry.go").write_text(
            'package main\nfunc main(){ http.HandleFunc("GET /other", ping) }'
        )
        self.assertEqual(self.inspect()["result"], "unknown")

    def test_partial_project_and_generated_input_are_not_original_evidence(self):
        self.project["parts"]["queries"]["issues"] = 1
        self.write_manifest()
        self.assertEqual(self.inspect()["result"], "unknown")
        self.project["parts"]["queries"]["issues"] = 0
        self.project["application"]["issues"] = [{"reason": "unsupported"}]
        self.write_manifest()
        self.assertEqual(self.inspect()["result"], "unknown")
        self.project["application"]["issues"] = []
        self.write_manifest()
        (self.source / "shifter.json").write_text("{}")
        self.assertEqual(self.inspect()["result"], "unknown")
        self.run.assert_not_called()

    def test_distinct_explicit_ruby_for_rails_source_and_two_generation_steps(self):
        (self.source / "config").mkdir()
        shutil.copyfile(
            self.output / "config/routes.rb", self.source / "config/routes.rb"
        )
        app = {"origin": "rails", "target": "to-rails"}
        with (
            snapshots([self.output], self.tool, source=self.source) as inputs,
            self.assertRaises(Unsupported),
        ):
            reproduce(inputs, app, "app")
        self.run.assert_not_called()
        steps = []

        def generate(command, **options):
            steps.append(command[2])
            self.assertEqual(command[1], "app")
            interpreter = Path(options["env"]["PATH"]) / "ruby"
            self.assertTrue(interpreter.samefile(self.tool))
            shutil.copytree(self.expected, command[4])
            return subprocess.CompletedProcess([], 0)

        self.run.side_effect = generate
        with snapshots(
            [self.output], self.tool, source=self.source, ruby=self.tool
        ) as inputs:
            self.assertEqual(reproduce(inputs, app, "app"), {"GET /ping"})
        self.assertEqual(steps, ["to-go", "to-rails"])

    def test_cli_protects_source_and_rejects_an_additional_comparison(self):
        args = [
            "inspect-shifter",
            "--root",
            str(self.output),
            "--shifter",
            str(self.tool),
            "--source",
            str(self.source),
            "--json",
        ]
        report = self.root / "report.json"
        for extra in (
            [str(self.source / "report.json")],
            [str(report), "--against", str(self.output)],
        ):
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                main([*args, *extra])
        self.run.assert_not_called()
        with redirect_stdout(StringIO()) as log:
            self.assertEqual(main([*args, str(report)]), 0)
        self.assertEqual(log.getvalue(), "candidates 1\n")
        self.assertNotIn(str(self.source), report.read_text())
