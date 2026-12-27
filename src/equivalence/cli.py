"""Command-line interface. Reports stay local and are only written on request."""

import argparse
import json
import os
import subprocess
from collections import Counter
from pathlib import Path

from . import Unsupported, compare
from .accuracy import accuracy
from .artifacts import output
from .batch_calendar import compare_calendar
from .batch_inventory import inventory_batches
from .batch_recovery import run_recovery
from .cli_html import report_html
from .flows import ALL_LAYERS, flows
from .follow import follow
from .generate import generate
from .graphs import graphs
from .inventory import inventory
from .parallel import run_cases
from .rails_audit import audit_rails, source_accuracy
from .rails_report import source_html, source_report
from .rails_surface import rails_surface
from .reconcile import reconcile
from .recording import read_json, record_cases
from .runtime import TRACE_LAYERS, load_observations, observations, pixels, replay


def _case_requirements(path):
    if path is None:
        return {}
    data = load_observations(path.read_text(encoding="utf-8"))
    if (
        not isinstance(data, dict)
        or not data
        or not all(isinstance(names, list) and names for names in data.values())
    ):
        raise Unsupported("expected per-case requirements")
    return data


def main(argv=None):
    parser = argparse.ArgumentParser(prog="equiv")
    commands = parser.add_subparsers(dest="mode", required=True)
    run = commands.add_parser(
        "follow",
        help="execute trusted Rails and Go test apps and extract request graphs",
    )
    for key in ("left", "right", "out"):
        run.add_argument("--" + key, required=True, type=Path)
    run.add_argument("--endpoint", action="append", required=True)
    run.add_argument("--value", action="append", default=[])
    run.add_argument(
        "--probe-query",
        metavar="KEY",
        help="exercise missing, repeated and malformed decimal query inputs",
    )
    for key in (
        "rails-command",
        "rails-example",
        "go-command",
        "go-package",
        "go-tags",
    ):
        run.add_argument("--" + key)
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
    check = commands.add_parser(
        "reconcile", help="check one Rails and Go route against saved observations"
    )
    check.add_argument("--rails", required=True, type=Path)
    check.add_argument("--go", required=True, type=Path)
    check.add_argument("--endpoint", required=True)
    check.add_argument("--left", required=True, type=Path)
    check.add_argument("--right", required=True, type=Path)
    check.add_argument("--table", action="append", default=[], metavar="MODEL=TABLE")
    check.add_argument("--transparent-block", action="append", default=[])
    check.add_argument("--require", choices=ALL_LAYERS, action="append", default=[])
    check.add_argument(
        "--trials", action="store_true", help="verify paired intervention bundles"
    )
    check.add_argument("--json", required=True, type=Path)
    generation = commands.add_parser(
        "generate", help="generate bounded requests from typed input domains"
    )
    generation.add_argument("--spec", type=Path, required=True)
    generation.add_argument("--out", type=Path, required=True)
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
        command.add_argument("--json", required=True, type=Path)
    for side in ("left", "right"):
        recovery.add_argument(
            "--" + side, required=True, nargs=2, metavar=("DRIVER", "DATABASE")
        )
    record = commands.add_parser(
        "record", help="run a trusted test driver against an isolated MySQL fixture"
    )
    inputs = record.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--requests", type=Path, help="JSON object of named requests")
    inputs.add_argument(
        "--batches", type=Path, help="JSON object of standalone jobs with kind and args"
    )
    record.add_argument("--driver", required=True, help="line-oriented test command")
    record.add_argument(
        "--deliveries",
        type=Path,
        help="receive HTTP and SMTP and check the expected list for each case",
    )
    record.add_argument(
        "--database", required=True, help="MySQL CLI command with -BNr and a database"
    )
    record.add_argument(
        "--variant",
        nargs=2,
        metavar=("DRIVER", "DATABASE"),
        action="append",
        default=[],
        help="repeat GETs against a single-change fixture",
    )
    record.add_argument(
        "--redis-port",
        type=int,
        action="append",
        help="observe a loopback Redis test port",
    )
    record.add_argument(
        "--search-port",
        type=int,
        action="append",
        help="observe a loopback OpenSearch test port",
    )
    record.add_argument(
        "--timeline",
        action="store_true",
        help="correlate SQL with observed service calls",
    )
    record.add_argument(
        "--worker",
        nargs="?",
        const="-",
        help="run a job worker (defaults to another driver process)",
    )
    record.add_argument("--max-jobs", type=int, default=64)
    record.add_argument("--job-timeout", type=int, default=90, help="seconds per job")
    record.add_argument(
        "--explore",
        nargs=2,
        metavar=("DRIVER", "DATABASE"),
        help="vary data in a separate writable MySQL clone",
    )
    record.add_argument(
        "--column",
        action="append",
        default=[],
        help="explicitly allow edits to table.column on the clone",
    )
    record.add_argument("--max-trials", type=int, default=16)
    record.add_argument(
        "--require-source",
        action="append",
        default=[],
        help="HTTP JSON pointer that must respond to at least one trial",
    )
    record.add_argument("--out", type=Path, required=True)
    races = commands.add_parser(
        "races",
        help="test concurrent jobs on disposable MySQL, Redis and OpenSearch fixtures",
    )
    races.add_argument(
        "--cases", type=Path, required=True, help="named job groups and checkpoints"
    )
    races.add_argument(
        "--driver", required=True, help="trusted checkpoint-aware job command"
    )
    races.add_argument("--database", help="MySQL CLI command with -BNr and a database")
    races.add_argument("--redis-port", type=int, help="isolated loopback Redis port")
    races.add_argument(
        "--redis-key",
        action="append",
        default=[],
        help="Redis DB 0 key to observe (repeatable)",
    )
    races.add_argument(
        "--search-port", type=int, help="isolated loopback OpenSearch port"
    )
    races.add_argument(
        "--search-doc",
        action="append",
        default=[],
        metavar="INDEX/ID",
        help="document to observe (repeatable)",
    )
    races.add_argument(
        "--reset",
        required=True,
        help="trusted fixture reset command run before each trial and after testing",
    )
    races.add_argument(
        "--job-timeout", type=int, default=90, help="seconds per driver reply or reset"
    )
    races.add_argument("--out", type=Path, required=True)
    for mode in ("compare", "traces", "pixels", "graphs", "flows"):
        cmd = commands.add_parser(mode)
        for side in ("left", "right"):
            cmd.add_argument("--" + side, required=True, type=Path)
        cmd.add_argument("--html", type=Path)
        cmd.add_argument("--json", type=Path)
        if mode == "flows":
            cmd.add_argument(
                "--contracts",
                type=Path,
                help="independent per-case expectations for each recorded side",
            )
            cmd.add_argument(
                "--publish-after-commit",
                metavar="KIND",
                help="check one committed write transaction followed by one enqueue in this job or @request",
            )
        if mode in ("flows", "traces"):
            cmd.add_argument(
                "--require-layer",
                choices=ALL_LAYERS if mode == "flows" else TRACE_LAYERS,
                action="append",
                default=[],
                help="require this layer in every case, including when missing on both sides",
            )
            cmd.add_argument(
                "--requirements",
                type=Path,
                help="JSON map of case names to required layers",
            )
        if mode == "flows":
            cmd.add_argument(
                "--expected",
                type=Path,
                help="score observations against independent per-case layer labels",
            )
            cmd.add_argument(
                "--baseline", help="show changes from a named case on each side"
            )
        if mode == "graphs":
            cmd.add_argument("--endpoint", action="append", default=[])
            cmd.add_argument("--observed", action="store_true")
        if mode == "compare":
            cmd.add_argument(
                "--verify-rails",
                action="store_true",
                help="boot trusted Rails apps in test mode and verify routes and Ruby methods",
            )
            cmd.add_argument("--endpoint", action="append", default=[])
            cmd.add_argument(
                "--ports",
                nargs=2,
                type=int,
                metavar=("LEFT", "RIGHT"),
                help="send inferred GETs to two explicit loopback ports",
            )
    args = parser.parse_args(argv)
    try:
        results = []
        flow_pair = None
        if args.mode == "rails-surface":
            report = rails_surface(args.root)
            if args.dispatch:
                from .dispatch import reconcile_dispatch

                report = reconcile_dispatch(
                    report, read_json(args.dispatch.read_text(encoding="utf-8"))
                )
                summary = report["dispatch"]
                print(
                    summary["observed"], "observed dynamic sites of", summary["total"]
                )
            output(args.json, json.dumps(report, indent=2) + "\n")
            print(
                len(report["surfaces"]), "feature groups,", len(report["gaps"]), "gaps"
            )
            return (
                2 if report["gaps"] or report["truncated"] or not report["files"] else 0
            )
        if args.mode in (
            "batch-inventory",
            "batch-calendar",
            "batch-replay",
            "deliveries",
        ):
            if os.path.lexists(args.json) or (
                getattr(args, "batches", None)
                and (
                    os.path.lexists(args.batches)
                    or args.batches.resolve() == args.json.resolve()
                )
            ):
                raise Unsupported("choose separate new output files")
            if args.mode == "batch-inventory":
                report = inventory_batches(
                    args.left, args.right, environment=args.environment
                )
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
        if args.mode == "audit-rails":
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
        if args.mode == "trace-rails":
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
            return (
                2
                if any(row["result"] == "unknown" for row in report["endpoints"])
                else 0
            )
        if args.mode == "inventory":
            routes = inventory(args.left, args.right, wrappers=args.transparent_block)
            output(args.json, json.dumps(routes, indent=2) + "\n")
            print(
                "Route candidates only",
                json.dumps(
                    {
                        k: len(v) if isinstance(v, list) else v
                        for k, v in routes.items()
                    },
                    sort_keys=True,
                ),
            )
            return 0
        if args.mode == "reconcile":
            tables = {}
            for option in args.table:
                model, _, table = option.partition("=")
                if not model.strip() or not table.strip() or model in tables:
                    parser.error("provide each table once as MODEL=TABLE")
                tables[model] = table
            report = reconcile(
                args.rails,
                args.go,
                args.endpoint,
                read_json(args.left.read_text(encoding="utf-8")),
                read_json(args.right.read_text(encoding="utf-8")),
                tables=tables,
                required=args.require,
                trials=args.trials,
                wrappers=args.transparent_block,
            )
            output(args.json, json.dumps(report, indent=2, allow_nan=False) + "\n")
            counts = report["counts"]
            print(json.dumps(counts, sort_keys=True))
            return 1 if "different" in counts else 2 if "unknown" in counts else 0
        if args.mode == "generate":
            cases = generate(read_json(args.spec.read_text(encoding="utf-8")))
            output(args.out, json.dumps(cases, indent=2, allow_nan=False) + "\n")
            return 0
        if args.mode == "races":
            if os.path.lexists(args.out):
                raise Unsupported("choose a new output file")
            records = run_cases(
                read_json(args.cases.read_text(encoding="utf-8")),
                args.driver,
                args.database,
                args.reset,
                timeout=args.job_timeout,
                redis_port=args.redis_port,
                redis_keys=args.redis_key,
                search_port=args.search_port,
                search_docs=args.search_doc,
            )
            output(args.out, json.dumps(records, indent=2, allow_nan=False) + "\n")
            for name, row in records.items():
                results.append(row["result"])
                print(name, row["result"], row["issues"].get("races", ""))
            return 1 if "conflict" in results else 2 if "unknown" in results else 0
        if args.mode == "record":
            if os.path.lexists(args.out):
                raise Unsupported("choose a new output file")
            cases = read_json(
                (args.requests or args.batches).read_text(encoding="utf-8")
            )
            expected = None
            if args.deliveries:
                expected = read_json(args.deliveries.read_text(encoding="utf-8"))
                if not isinstance(expected, dict):
                    raise Unsupported("expected a delivery map keyed by case")
            records = record_cases(
                cases,
                args.driver,
                args.database,
                args.variant,
                redis_port=args.redis_port,
                search_port=args.search_port,
                timeline=args.timeline,
                worker=args.worker,
                max_jobs=args.max_jobs,
                job_timeout=args.job_timeout,
                clone=args.explore,
                columns=args.column,
                max_trials=args.max_trials,
                required_paths=args.require_source,
                standalone=args.batches is not None,
                deliveries=expected,
            )
            output(args.out, json.dumps(records, indent=2, allow_nan=False) + "\n")
            if args.deliveries:
                verdicts = {row["delivery"]["result"] for row in records.values()}
                if "different" in verdicts:
                    return 1
                if "unknown" in verdicts:
                    return 2
            return 2 if any(row["issues"] for row in records.values()) else 0
        if args.mode == "follow":
            if args.out.exists():
                raise Unsupported("choose a new output directory")
            report, a, b = follow(
                args.left,
                args.right,
                args.endpoint,
                values=args.value,
                probe_query=args.probe_query,
                rails_command=args.rails_command,
                rails_example=args.rails_example,
                go_command=args.go_command,
                go_package=args.go_package,
                go_tags=args.go_tags,
            )
            args.out.mkdir(parents=True, mode=0o700)
            for name, doc in (("rails", a), ("go", b), ("report", report)):
                output(args.out / (name + ".json"), json.dumps(doc, ensure_ascii=False))
            output(args.out / "index.html", report_html(report))
            for row in report["endpoints"]:
                print(
                    row["endpoint"],
                    row["result"],
                    "HTTP",
                    row["http_result"],
                    row["http_changes"],
                )
                if "query" in row:
                    print("  reads", row["query"]["key"], row["query"]["reads"])
                for side in row["execution"]:
                    print(
                        " ",
                        side["handler"],
                        side["http"]["status"],
                        side["service_counts"],
                        side["limits"],
                    )
            return 1 if "different" in report["counts"] else 2
        if args.mode == "compare":
            endpoints = [item for value in args.endpoint for item in value.split(",")]
            report = compare(
                args.left, args.right, endpoints, verify_rails=args.verify_rails
            )
            if args.ports:
                replay(report, args.ports)
            for row in report["endpoints"]:
                results.append(row["result"])
                evidence = row.get("reason", row.get("witness", ""))
                print(row["endpoint"], row["result"], evidence)
                results.extend(
                    v for sample in row.get("http", []) for v in sample.values()
                )
            if args.ports:
                report["counts"]["http"] = dict(
                    Counter(
                        v
                        for row in report["endpoints"]
                        for case in row["http"]
                        for v in case.values()
                    )
                )
                print("HTTP", report["counts"]["http"])
        elif args.mode == "graphs":
            loader = load_observations if args.observed else json.loads
            pair = [
                loader(p.read_text(encoding="utf-8")) for p in (args.left, args.right)
            ]
            if not all(isinstance(d, dict) and "graphs" in d for d in pair):
                raise Unsupported("expected graph documents")
            report = graphs(*pair, args.endpoint, runtime=args.observed)
            for row in report["endpoints"]:
                results.append(row["result"])
                print(row["endpoint"], row["result"], row.get("reason", ""))
                for key, item in row.get("layers", {}).items():
                    print(
                        " ",
                        key,
                        item["result"],
                        item.get("shared", "-"),
                        item["left"],
                        item["right"],
                    )
        elif args.mode == "flows":
            flow_pair = [
                load_observations(path.read_text(encoding="utf-8"))
                for path in (args.left, args.right)
            ]
            requirements = _case_requirements(args.requirements)
            if args.expected:
                labels = load_observations(args.expected.read_text(encoding="utf-8"))
                if not isinstance(labels, dict) or not all(
                    isinstance(v, dict) for v in labels.values()
                ):
                    raise Unsupported("expected per-case layer labels")
                for case, layers in labels.items():
                    requirements.setdefault(case, []).extend(layers)
            contracts = None
            if args.contracts:
                contracts = load_observations(
                    args.contracts.read_text(encoding="utf-8")
                )
                if not isinstance(contracts, dict):
                    raise Unsupported("expected case contracts")
            report = flows(
                *flow_pair,
                baseline=args.baseline,
                required=args.require_layer,
                requirements=requirements,
                publish_after_commit=args.publish_after_commit,
                contracts=contracts,
            )
            results.extend(report["counts"])
            if "contract_counts" in report:
                print(
                    "Contracts", json.dumps(report["contract_counts"], sort_keys=True)
                )
                results.extend(
                    "different" if key == "violation" else key
                    for key in report["contract_counts"]
                )
            if args.expected:
                score = report["accuracy"] = accuracy(report, labels)
                print(
                    "Labeled observations", json.dumps(score["overall"], sort_keys=True)
                )
                for mistake in score["mistakes"]:
                    results.append(
                        "unknown" if mistake["actual"] == "unknown" else "different"
                    )
            print("Impact", json.dumps(report["impact_counts"], sort_keys=True))
            if report["unrecorded_counts"]:
                print(
                    "Not recorded on either side",
                    json.dumps(report["unrecorded_counts"], sort_keys=True),
                )
            for row in report["observations"]:
                if "contract" in row:
                    for side in ("left", "right"):
                        reading = row["contract"][side]
                        if "reason" in reading:
                            print(row["case"], side, "unknown", reading["reason"])
                        for name, check in reading.get("checks", {}).items():
                            if check["result"] != "match":
                                print(
                                    row["case"],
                                    side,
                                    name,
                                    check["result"],
                                    check.get("paths")
                                    or check.get("missing")
                                    or check.get("reason", ""),
                                )
                if "publication" in row:
                    for side in ("left", "right"):
                        outcome = row["publication"][side]["result"]
                        print(row["case"], side, "publication", outcome)
                        results.append(
                            "different" if outcome == "violation" else outcome
                        )
                if row["result"] != "match":
                    print(
                        row["case"], row["result"], row["impact"], row.get("reason", "")
                    )
                    for name, layer in row["layers"].items():
                        if layer["result"] != "match":
                            print(
                                " ",
                                name,
                                layer["result"],
                                layer.get("paths", []) + layer.get("reasons", []),
                            )
            print(json.dumps(report["counts"], sort_keys=True))
        elif args.mode == "pixels":
            check = pixels(args.left, args.right)
            results.append(check["result"])
            report = {
                "version": 1,
                "scope": "Exact RGBA comparison",
                "observations": [check],
                "counts": {check["result"]: 1},
            }
            print(json.dumps(check))
        else:
            rows = observations(
                *(
                    load_observations(p.read_text(encoding="utf-8"))
                    for p in (args.left, args.right)
                ),
                required=args.require_layer,
                requirements=_case_requirements(args.requirements),
            )
            counts = {}
            for item in rows:
                for layer, value in item["layers"].items():
                    results.append(value)
                    counts.setdefault(layer, Counter())[value] += 1
            report = {
                "version": 1,
                "scope": "Equality of supplied observations",
                "observations": rows,
                "counts": counts,
            }
            print(json.dumps(counts, sort_keys=True))
        if args.json:
            output(args.json, json.dumps(report, indent=2) + "\n")
        if args.html:
            output(args.html, report_html(report, flow_pair))
        return 1 if "different" in results else 2 if "unknown" in results else 0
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
