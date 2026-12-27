"""Plan batches, replay them, and compare deliveries on isolated receivers."""

import json
import os
from pathlib import Path

from . import Unsupported
from .artifacts import output
from .batch_calendar import compare_calendar
from .batch_inventory import inventory_batches
from .batch_recovery import run_recovery
from .observation_json import read_json


def register(commands):
    deliveries = commands.add_parser(
        "deliveries", help="compare real HTTP and SMTP deliveries at isolated receivers"
    )
    for side in ("left", "right"):
        deliveries.add_argument("--" + side, required=True, metavar="DRIVER")
    batch_sources = commands.add_parser(
        "batch-inventory",
        help="suggest Rails jobs and Go workers without executing them",
    )
    batch_sources.add_argument("--left", required=True, type=Path, help="Rails root")
    batch_sources.add_argument("--right", required=True, type=Path, help="Go root")
    batch_sources.add_argument("--environment", default="production")
    calendar = commands.add_parser(
        "batch-calendar", help="compare scheduled instants in a bounded UTC window"
    )
    recovery = commands.add_parser(
        "batch-replay",
        help="interrupt, resume and redeliver a batch on two isolated MySQL fixtures",
    )
    for command in (calendar, recovery, deliveries):
        command.add_argument("--spec", required=True, type=Path)
    for command in (batch_sources, calendar):
        command.add_argument(
            "--batches", type=Path, help="write cases for record --batches"
        )
    for command in (batch_sources, calendar, recovery, deliveries):
        command.set_defaults(handler=_run)
        command.add_argument("--json", required=True, type=Path)
    for side in ("left", "right"):
        recovery.add_argument(
            "--" + side, required=True, nargs=2, metavar=("DRIVER", "DATABASE")
        )


def _run(args):
    if os.path.lexists(args.json) or (
        getattr(args, "batches", None)
        and (
            os.path.lexists(args.batches)
            or args.batches.resolve() == args.json.resolve()
        )
    ):
        raise Unsupported("choose separate new output files")
    if args.mode == "batch-inventory":
        report = inventory_batches(args.left, args.right, environment=args.environment)
        incomplete = (
            not report["pairs"]
            or report["ambiguous"]
            or report["left_only"]
            or report["right_only"]
            or report["left"]["gaps"]
            or report["right"]["gaps"]
        )
        print(
            len(report["pairs"]),
            "candidate pairs,",
            len(report["ambiguous"]),
            "ambiguous",
        )
        code = 2 if incomplete else 0
    else:
        spec = read_json(args.spec.read_text(encoding="utf-8"))
        if args.mode == "batch-calendar":
            report = compare_calendar(spec)
        elif args.mode == "deliveries":
            from .delivery import run_deliveries

            report = run_deliveries(spec, args.left, args.right)
        else:
            report = run_recovery(spec, args.left, args.right)
        print(report["result"], report.get("reason", ""))
        code = {"match": 0, "different": 1, "unknown": 2}[report["result"]]
    output(args.json, json.dumps(report, indent=2, allow_nan=False) + "\n")
    if getattr(args, "batches", None):
        if not report["batches"]:
            print("No batch cases available")
            return 2
        output(
            args.batches,
            json.dumps(report["batches"], indent=2, allow_nan=False) + "\n",
        )
    return code
