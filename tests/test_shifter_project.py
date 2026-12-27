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

    def test_cli_reports_files_without_claiming_routes(self):
        report = self.base / "report.json"
        with redirect_stdout(StringIO()) as stdout:
            code = main(
                [
                    "reproduce-shifter-project",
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
        self.assertEqual((code, stdout.getvalue()), (0, "reproduced 2\n"))
        self.assertEqual(
            set(json.loads(report.read_text())),
            {"result", "version", "scope", "files", "target"},
        )
        self.assertNotIn("private", report.read_text())
        self.assertFalse(self.run.call_args.args[0][-1].exists())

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
