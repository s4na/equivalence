"""Inspect route and Rails source candidates without booting applications."""

import json
from pathlib import Path

from .artifacts import output
from .inventory import inventory
from .observation_json import read_json
from .rails_audit import audit_rails, source_accuracy
from .rails_report import source_html, source_report
from .rails_surface import rails_surface


def register_inspection(commands):
    candidates = commands.add_parser(
        "inventory", help="list literal route candidates without executing applications"
    )
    candidates.add_argument(
        "--transparent-block",
        action="append",
        default=[],
        help="treat a verified Rails wrapper as path-neutral",
    )
    for name in ("left", "right", "json"):
        candidates.add_argument("--" + name, type=Path, required=True)
    audit = commands.add_parser(
        "audit-rails",
        help="inventory jobs, recurring tasks and controller responses without booting Rails",
    )
    audit.add_argument("--root", type=Path, required=True)
    audit.add_argument("--json", type=Path, required=True)
    audit.add_argument("--environment", default="production")
    audit.add_argument("--endpoint", action="append", default=[])
    audit.add_argument("--transparent-block", action="append", default=[])
    audit.add_argument("--expected", type=Path, help="independent source fact labels")
    trace = commands.add_parser(
        "trace-rails",
        help="follow Rails JSON source paths without executing the application",
    )
    trace.add_argument("--root", type=Path, required=True)
    trace.add_argument("--endpoint", action="append", required=True)
    trace.add_argument("--transparent-block", action="append", default=[])
    trace.add_argument(
        "--assigns",
        action="append",
        default=[],
        metavar="HELPER=@VARIABLE",
        help="explicitly assume a helper stores its arguments in an instance variable",
    )
    trace.add_argument("--json", type=Path, required=True)
    trace.add_argument("--html", type=Path)
    candidates.set_defaults(handler=_inventory)
    audit.set_defaults(handler=_audit)
    trace.set_defaults(handler=_trace)


def _inventory(args):
    routes = inventory(args.left, args.right, wrappers=args.transparent_block)
    output(args.json, json.dumps(routes, indent=2) + "\n")
    print(
        "Route candidates only",
        json.dumps(
            {k: len(v) if isinstance(v, list) else v for k, v in routes.items()},
            sort_keys=True,
        ),
    )
    return 0


def _audit(args):
    report = audit_rails(
        args.root, args.endpoint, args.transparent_block, args.environment
    )
    incomplete = bool(report["gaps"]) or any(
        row["result"] == "unknown" for row in report["endpoints"].values()
    )
    code = 2 if incomplete else 0
    if args.expected:
        labels = read_json(args.expected.read_text(encoding="utf-8"))
        score = report["accuracy"] = source_accuracy(report, labels)
        overall = score["overall"]
        if overall["fp"] or overall["fn"]:
            code = 1
        elif score["mistakes"]:
            code = 2
        print("Labeled candidates", json.dumps(overall, sort_keys=True))
    output(args.json, json.dumps(report, indent=2) + "\n")
    print(report["scope"])
    print(
        json.dumps(
            {
                key: len(report[key])
                for key in (
                    "endpoints",
                    "statuses",
                    "jobs",
                    "enqueues",
                    "batches",
                    "gaps",
                )
            }
        )
    )
    return code


def _trace(args):
    report = source_report(
        args.root, args.endpoint, args.transparent_block, args.assigns
    )
    output(args.json, json.dumps(report, indent=2) + "\n")
    if args.html:
        output(args.html, source_html(report))
    print(report["scope"])
    for i, row in enumerate(report["endpoints"], 1):
        print(
            i,
            row["result"],
            len(row["queries"]),
            "operations",
            len(row["outputs"]),
            "fields",
            sum(bool(o["paths"]) for o in row["outputs"]),
            "with input-to-query paths",
            len(row["gaps"]),
            "gaps",
        )
    return 2 if any(row["result"] == "unknown" for row in report["endpoints"]) else 0


def register_surface(commands):
    surface = commands.add_parser(
        "rails-surface", help="find Rails features that need separate runtime checks"
    )
    surface.add_argument("--root", required=True, type=Path)
    surface.add_argument("--json", required=True, type=Path)
    surface.add_argument(
        "--dispatch",
        type=Path,
        help="reconcile dynamic sites against local execution evidence",
    )
    surface.set_defaults(handler=_surface)


def _surface(args):
    report = rails_surface(args.root)
    if args.dispatch:
        from .dispatch import reconcile_dispatch

        report = reconcile_dispatch(
            report, read_json(args.dispatch.read_text(encoding="utf-8"))
        )
        summary = report["dispatch"]
        print(summary["observed"], "observed dynamic sites of", summary["total"])
    output(args.json, json.dumps(report, indent=2) + "\n")
    print(len(report["surfaces"]), "feature groups,", len(report["gaps"]), "gaps")
    return 2 if report["gaps"] or report["truncated"] or not report["files"] else 0
