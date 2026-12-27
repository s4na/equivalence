"""Inspect a generated server with an explicitly selected verifier."""

import json
from pathlib import Path

from .artifacts import output
from .model import require
from .shifter import inspect_shifter


def register(commands):
    command = commands.add_parser(
        "inspect-shifter",
        help="check generated handler bindings with a local Shifter CLI",
    )
    command.add_argument("--root", type=Path, required=True)
    command.add_argument(
        "--shifter",
        type=Path,
        required=True,
        help="absolute path to a trusted executable",
    )
    command.add_argument("--json", type=Path, required=True)
    command.set_defaults(handler=_inspect)


def _inspect(args):
    require(
        not args.json.resolve().is_relative_to(args.root.resolve()),
        "write the report outside the inspected application",
    )
    report = inspect_shifter(args.root, args.shifter)
    output(args.json, json.dumps(report, indent=2) + "\n")
    print(report["result"], len(report["routes"]))
    return 2 if report["result"] == "unknown" else 0
