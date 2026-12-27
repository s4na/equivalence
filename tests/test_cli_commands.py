"""Exercise command registration without starting a driver or an application."""

import argparse
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from equivalence import cli, cli_compare
from equivalence.artifacts import output
from equivalence.cli import main, parser_for_commands


class CommandTest(unittest.TestCase):
    def test_traces_can_be_used_with_the_comparison_group_alone(self):
        parser = argparse.ArgumentParser()
        cli_compare.register(parser.add_subparsers(dest="mode", required=True))
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "traces.json"
            output(path, '{"case":{"http":{"status":200}}}')
            args = parser.parse_args(
                [
                    "traces",
                    "--left",
                    str(path),
                    "--right",
                    str(path),
                    "--require-layer",
                    "sqlite",
                ]
            )
            with redirect_stdout(StringIO()) as log:
                self.assertEqual(args.handler(args), 2)
            self.assertIn('"unknown": 1', log.getvalue())

    def test_parser_instances_do_not_share_repeatable_options(self):
        one = parser_for_commands()
        other = parser_for_commands()
        args = ["inventory", "--left", "a", "--right", "b", "--json", "out"]
        first = one.parse_args([*args, "--transparent-block", "outer"])
        self.assertEqual(first.transparent_block, ["outer"])
        self.assertEqual(other.parse_args(args).transparent_block, [])

    def test_reconcile_keeps_the_top_level_diagnostic(self):
        with redirect_stderr(StringIO()) as log, self.assertRaises(SystemExit) as err:
            main(
                [
                    "reconcile",
                    "--rails",
                    "a",
                    "--go",
                    "b",
                    "--left",
                    "l",
                    "--right",
                    "r",
                    "--json",
                    "out",
                    "--endpoint",
                    "GET /",
                    "--table",
                    "broken",
                ]
            )
        self.assertEqual(err.exception.code, 2)
        self.assertIn(
            "equiv: error: provide each table once as MODEL=TABLE", log.getvalue()
        )

    def test_cli_still_exposes_the_artifact_writer(self):
        self.assertIs(cli.output, output)

    def test_artifacts_never_replace_an_earlier_result(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "reports" / "result"
            output(path, "first")
            with self.assertRaises(FileExistsError):
                output(path, "second")
            self.assertEqual(path.read_text(encoding="utf-8"), "first")
