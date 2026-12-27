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
    compare = command.add_mutually_exclusive_group()
    compare.add_argument(
        "--against", type=Path, help="compare with another generated application"
    )
    compare.add_argument(
        "--source",
        type=Path,
        help="regenerate a complete app or project from its original source",
    )
    command.add_argument(
        "--ruby",
        type=Path,
        help="absolute path to a trusted Ruby executable for Rails source",
    )
    command.add_argument("--json", type=Path, required=True)
    command.set_defaults(handler=_inspect)


def _inspect(args):
    require(
        all(
            not args.json.resolve().is_relative_to(root.resolve())
            for root in (args.root, args.against, args.source)
            if root is not None
        ),
        "write the report outside the inspected application",
    )
    report = inspect_shifter(
        args.root,
        args.shifter,
        against=args.against,
        source=args.source,
        ruby=args.ruby,
    )
    output(args.json, json.dumps(report, indent=2) + "\n")
    rows = report.get("differences") or report["routes"]
    print(report["result"], len(rows))
    return {"candidates": 0, "plan_difference": 1, "unknown": 2}[report["result"]]
