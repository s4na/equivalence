"""Compare supplied observations, sources and graphs, and report verdicts."""

import json
from collections import Counter
from pathlib import Path

from . import Unsupported, compare, compare_functions
from .accuracy import accuracy
from .artifacts import output
from .cli_html import report_html
from .flows import ALL_LAYERS, flows
from .graphs import graphs
from .reconcile import reconcile
from .runtime import (
    TRACE_LAYERS,
    load_observations,
    observations,
    pixels,
    read_json,
    replay,
)


def register_reconcile(commands):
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
    check.set_defaults(handler=_reconcile)


def _reconcile(args):
    tables = {}
    for option in args.table:
        model, _, table = option.partition("=")
        if not model.strip() or not table.strip() or model in tables:
            raise Unsupported("provide each table once as MODEL=TABLE")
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


def _functions(args):
    report = compare_functions(
        args.left, args.right, args.function, input_bits=args.input_bits
    )
    if args.json:
        output(args.json, json.dumps(report, indent=2) + "\n")
    if "counts" in report:
        print(json.dumps(report["counts"], sort_keys=True))
    else:
        print("unknown", report["reason"])
    return {"equivalent": 0, "different": 1, "unknown": 2}[report["result"]]


def _register_functions(commands):
    functions = commands.add_parser(
        "compare-functions", help="compare standalone Go and Ruby integer functions"
    )
    functions.add_argument("--left", type=Path, required=True)
    functions.add_argument("--right", type=Path, required=True)
    functions.add_argument(
        "--function", action="append", default=[], help="select a name, repeat for more"
    )
    functions.add_argument(
        "--input-bits",
        type=int,
        choices=(32, 64),
        default=64,
        help="signed input range (Go int operations still use 64 bits)",
    )
    functions.add_argument("--json", type=Path)
    functions.set_defaults(handler=_functions)


def register(commands):
    _register_functions(commands)
    handlers = {
        "compare": _compare,
        "traces": _traces,
        "pixels": _pixels,
        "graphs": _graphs,
        "flows": _flows,
    }
    for mode, handler in handlers.items():
        cmd = commands.add_parser(mode)
        cmd.set_defaults(handler=handler)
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
        if mode == "traces":
            cmd.add_argument(
                "--require-field",
                metavar="/LAYER/FIELD",
                action="append",
                default=[],
                help="require this JSON pointer in each trace case, including when absent on both sides",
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
                help="JSON map of case names to required layers"
                + (" or field pointers" if mode == "traces" else ""),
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


def _finish(args, report, results, flow_pair=None):
    if args.json:
        output(args.json, json.dumps(report, indent=2) + "\n")
    if args.html:
        output(args.html, report_html(report, flow_pair))
    return 1 if "different" in results else 2 if "unknown" in results else 0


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


def _compare(args):
    results = []
    endpoints = [item for value in args.endpoint for item in value.split(",")]
    report = compare(args.left, args.right, endpoints, verify_rails=args.verify_rails)
    if args.ports:
        replay(report, args.ports)
    for row in report["endpoints"]:
        results.append(row["result"])
        evidence = row.get("reason", row.get("witness", ""))
        print(row["endpoint"], row["result"], evidence)
        results.extend(v for sample in row.get("http", []) for v in sample.values())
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
    return _finish(args, report, results)


def _graphs(args):
    results = []
    loader = load_observations if args.observed else json.loads
    pair = [loader(p.read_text(encoding="utf-8")) for p in (args.left, args.right)]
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
    return _finish(args, report, results)


def _pixels(args):
    results = []
    check = pixels(args.left, args.right)
    results.append(check["result"])
    report = {
        "version": 1,
        "scope": "Exact RGBA comparison",
        "observations": [check],
        "counts": {check["result"]: 1},
    }
    print(json.dumps(check))
    return _finish(args, report, results)


def _traces(args):
    results = []
    rows = observations(
        *(
            load_observations(p.read_text(encoding="utf-8"))
            for p in (args.left, args.right)
        ),
        required=args.require_layer,
        requirements=_case_requirements(args.requirements),
        fields=args.require_field,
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
    return _finish(args, report, results)


def _flows(args):
    results = []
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
        contracts = load_observations(args.contracts.read_text(encoding="utf-8"))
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
        print("Contracts", json.dumps(report["contract_counts"], sort_keys=True))
        results.extend(
            "different" if key == "violation" else key
            for key in report["contract_counts"]
        )
    if args.expected:
        score = report["accuracy"] = accuracy(report, labels)
        print("Labeled observations", json.dumps(score["overall"], sort_keys=True))
        for mistake in score["mistakes"]:
            results.append("unknown" if mistake["actual"] == "unknown" else "different")
    print("Impact", json.dumps(report["impact_counts"], sort_keys=True))
    if report["unrecorded_counts"]:
        print(
            "Not recorded on either side",
            json.dumps(report["unrecorded_counts"], sort_keys=True),
        )
    results.extend(_flow_outcomes(report))
    print(json.dumps(report["counts"], sort_keys=True))
    return _finish(args, report, results, flow_pair)


def _flow_outcomes(report):
    results = []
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
                results.append("different" if outcome == "violation" else outcome)
        if row["result"] != "match":
            print(row["case"], row["result"], row["impact"], row.get("reason", ""))
            for name, layer in row["layers"].items():
                if layer["result"] != "match":
                    print(
                        " ",
                        name,
                        layer["result"],
                        layer.get("paths", []) + layer.get("reasons", []),
                    )
    return results
