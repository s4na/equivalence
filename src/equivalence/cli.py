"""Parse commands and translate common failures to CLI diagnostics."""

import argparse
import subprocess

from . import Unsupported, cli_batch, cli_capture, cli_compare, cli_shifter, cli_source
from .artifacts import output
from .cli_html import report_html

__all__ = ["main", "output", "report_html"]


def parser_for_commands():
    parser = argparse.ArgumentParser(prog="equiv")
    commands = parser.add_subparsers(dest="mode", required=True)
    cli_capture.register_follow(commands)
    cli_source.register_inspection(commands)
    cli_shifter.register(commands)
    cli_compare.register_reconcile(commands)
    cli_capture.register_generate(commands)
    cli_source.register_surface(commands)
    cli_batch.register(commands)
    cli_capture.register_record(commands)
    cli_capture.register_races(commands)
    cli_compare.register(commands)
    return parser


def main(argv=None):
    parser = parser_for_commands()
    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except Unsupported as exc:
        if args.mode == "compare" and str(exc) in (
            "source syntax error",
            "no supported literal routes found",
        ):
            parser.error(
                f"{exc}. Use equiv inventory to list route candidates separately."
            )
        parser.error(str(exc))
    except subprocess.SubprocessError:
        parser.error("A recording command timed out or failed.")
    except (OSError, ValueError):
        parser.error("Check the input format and paths. Output files must be new.")


if __name__ == "__main__":
    raise SystemExit(main())
