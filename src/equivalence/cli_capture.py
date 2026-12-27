"""Generate inputs and collect observations from trusted drivers."""

import json
import os
from pathlib import Path

from . import Unsupported
from .artifacts import output
from .cli_html import report_html
from .follow import follow
from .generate import generate
from .observation_json import read_json
from .parallel import run_cases
from .recording import record_cases


def register_follow(commands):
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
    run.set_defaults(handler=_follow)


def _follow(args):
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


def register_generate(commands):
    generation = commands.add_parser(
        "generate", help="generate bounded requests from typed input domains"
    )
    generation.add_argument("--spec", type=Path, required=True)
    generation.add_argument("--out", type=Path, required=True)
    generation.set_defaults(handler=_generate)


def _generate(args):
    cases = generate(read_json(args.spec.read_text(encoding="utf-8")))
    output(args.out, json.dumps(cases, indent=2, allow_nan=False) + "\n")
    return 0


def register_record(commands):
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
    record.set_defaults(handler=_record)


def _record(args):
    if os.path.lexists(args.out):
        raise Unsupported("choose a new output file")
    cases = read_json((args.requests or args.batches).read_text(encoding="utf-8"))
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


def register_races(commands):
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
    races.set_defaults(handler=_races)


def _races(args):
    results = []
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
