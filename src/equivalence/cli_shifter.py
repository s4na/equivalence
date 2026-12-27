"""Inspect a generated server with an explicitly selected verifier."""

import json
from pathlib import Path

from .artifacts import output
from .model import require
from .shifter import inspect_shifter
from .shifter_native import reproduce_native
from .shifter_project import reproduce_project
from .shifter_schema import reproduce_schema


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

    files = commands.add_parser(
        "reproduce-shifter-project",
        help="check generated files, including partial projects, without checking behavior",
    )
    files.add_argument("--root", type=Path, required=True)
    files.add_argument("--source", type=Path, required=True)
    files.add_argument("--shifter", type=Path, required=True)
    files.add_argument("--ruby", type=Path)
    files.add_argument(
        "--go-package", type=Path, help="HTTP package relative to source"
    )
    files.add_argument("--schema", type=Path, help="schema file relative to source")
    files.add_argument("--sql-root", type=Path, help="SQL directory relative to source")
    files.add_argument("--table", help="Go route table name")
    files.add_argument(
        "--require-endpoints",
        action="store_true",
        help="also require unique route patterns, all handlers and no application issues",
    )
    files.add_argument("--json", type=Path, required=True)
    files.set_defaults(handler=_reproduce)

    schema = commands.add_parser(
        "reproduce-shifter-schema",
        help="compare reproduced SQLite declarations with the Rails schema without executing either",
    )
    for option in ("--source", "--root", "--shifter", "--ruby", "--json"):
        schema.add_argument(option, type=Path, required=True)
    schema.set_defaults(handler=_schema)

    native = commands.add_parser(
        "reproduce-shifter-native",
        help="reproduce a native Rails or Go server without running the application",
    )
    native.add_argument("--root", type=Path, required=True)
    native.add_argument("--source", type=Path, required=True)
    native.add_argument("--shifter", type=Path, required=True)
    native.add_argument("--ruby", type=Path, help="required when reading Rails source")
    native.add_argument(
        "--package", help="Go entry package relative to a module supplied as --source"
    )
    native.add_argument("--json", type=Path, required=True)
    native.set_defaults(handler=_native)
    for parser in (files, native):
        parser.add_argument(
            "--audit-gaps",
            action="store_true",
            help="locate missing handlers, declarations and passing test observations",
        )
        parser.add_argument(
            "--evidence",
            type=Path,
            help="compare local source and generated observations with contracts (implies --audit-gaps)",
        )
        parser.add_argument(
            "--test-plan",
            type=Path,
            help="check both sets of observations against a separate set of required cases (implies --audit-gaps)",
        )


def _resolve(path):
    try:
        return path.resolve()
    except RuntimeError:
        # Python 3.11 and 3.12 include the local path in symlink loop errors.
        raise ValueError("invalid inspection path") from None


def _audit_options(args):
    paths = [
        _resolve(path)
        for path in (args.json, args.evidence, args.test_plan)
        if path is not None
    ]
    require(
        len(set(paths)) == len(paths),
        "choose separate files for the report, plan and observations",
    )
    if args.test_plan is not None:
        _outside(args.test_plan, args.root, args.source)
    return {
        "audit_gaps": args.audit_gaps,
        "evidence": args.evidence,
        "test_plan": args.test_plan,
    }


def _schema(args):
    _outside(args.json, args.root, args.source)
    report = reproduce_schema(
        args.root, args.shifter, source=args.source, ruby=args.ruby
    )
    output(args.json, json.dumps(report, indent=2) + "\n")
    print(report["result"], report.get("files", 0))
    return {"reproduced": 0, "different": 1, "unknown": 2}[report["result"]]


def _native(args):
    _outside(args.json, args.root, args.source)
    report = reproduce_native(
        args.root,
        args.shifter,
        source=args.source,
        ruby=args.ruby,
        package=args.package,
        **_audit_options(args),
    )
    output(args.json, json.dumps(report, indent=2) + "\n")
    if report["result"] == "reproduced":
        print("reproduced", report["files"], "routes", report["routes"])
        return 0
    print("unknown", report.get("files", 0))
    return 2


def _reproduce(args):
    _outside(args.json, args.root, args.source)
    report = reproduce_project(
        args.root,
        args.shifter,
        source=args.source,
        ruby=args.ruby,
        package=args.go_package,
        schema=args.schema,
        sql_root=args.sql_root,
        table=args.table,
        require_endpoints=args.require_endpoints,
        **_audit_options(args),
    )
    output(args.json, json.dumps(report, indent=2) + "\n")
    summary = [report["result"], report.get("files", 0)]
    if coverage := report.get("coverage"):
        summary.extend(["endpoints", f"{coverage['endpoints']}/{coverage['routes']}"])
        if "flow_routes" in coverage:
            for count in ("flow_routes", "remaining"):
                summary.extend([count, coverage[count]])
        if "ambiguous_patterns" in coverage:
            for count in ("manual", "ambiguous_patterns", "ambiguous_routes"):
                summary.extend([count, coverage[count]])
    print(*summary)
    return 0 if report["result"] == "reproduced" else 2


def _outside(path, *roots):
    require(
        all(
            not _resolve(path).is_relative_to(_resolve(root))
            for root in roots
            if root is not None
        ),
        "write the report outside the inspected application",
    )


def _inspect(args):
    _outside(args.json, args.root, args.against, args.source)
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
