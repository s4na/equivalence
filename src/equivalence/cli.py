"""Command-line interface. Reports stay local and are only written on request."""

import argparse
import json
import os
from collections import Counter
from html import escape
from pathlib import Path

from . import Unsupported, compare
from .follow import follow
from .graphs import graphs
from .runtime import load_observations, observations, pixels, replay


def graph_details(item):
    parts = []
    if "execution" in item:
        parts.append(
            "<p>HTTP changes · "
            + escape(", ".join(item["http_changes"]) or "none")
            + "</p>"
        )
        for side, summary in zip(("Rails", "Go"), item["execution"], strict=True):
            parts.append(
                "<details><summary>"
                + side
                + " · "
                + escape(str(summary["handler"]))
                + "</summary><pre>"
                + escape(json.dumps(summary, indent=2, ensure_ascii=False))
                + "</pre></details>"
            )
        if item.get("reason"):
            parts.append(escape(item["reason"]))
    for name, layer in item["layers"].items():
        counts = f"left {layer['left']} · right {layer['right']}"
        if "shared" in layer:
            counts += f" · shared {layer['shared']}"
        status = layer["result"]
        parts.append(
            f'<details><summary class="{status}">{escape(name)} · {status} · {counts}</summary>'
        )
        for key, pair in layer.get("changes", {}).items():
            parts.append(f"<pre>{escape(key)}</pre>")
            for side, evidence in zip(("Left", "Right"), pair, strict=True):
                if evidence:
                    trail = " → ".join(str(i) for i in evidence["path"])
                    location = escape(str(evidence["location"] or ""))
                    parts.append(
                        f"<div>{side} × {evidence['count']} · {location} · {escape(trail)}</div>"
                    )
        if layer.get("changed_indices"):
            parts.append(
                "<p>Changed positions " + escape(str(layer["changed_indices"])) + "</p>"
            )
        parts.append("</details>")
    return "".join(parts)


def report_html(report):
    body = """<!doctype html><html lang=en><meta charset=utf-8><title>Equivalence</title>
<style>body{max-width:70rem;margin:4% auto;padding:0 1rem;font:16px/1.5 system-ui;color:#142d42}
table{width:100%;border-collapse:collapse}th,td{padding:.7rem;border-bottom:1px solid #ccc;text-align:left}
th{background:#eef3f8}pre{white-space:pre-wrap;overflow-wrap:anywhere}.different{color:#ac2222}.equivalent{color:#006443}
.unknown{color:#7d5400}summary{cursor:pointer}details{margin:.45rem 0}td{vertical-align:top;overflow-wrap:anywhere}</style><h1>Equivalence</h1>"""
    body += "<p>" + escape(report["scope"]) + "</p>"
    if "layer_counts" in report:
        body += "<h2>Cases by layer</h2><table><tr><th>Layer<th>Match<th>Different<th>Unknown"
        for name, counts in report["layer_counts"].items():
            body += f"<tr><td>{escape(name)}" + "".join(
                f"<td>{counts.get(k, 0)}" for k in ("match", "different", "unknown")
            )
        body += "</table>"
    if "endpoints" in report:
        body += "<table><tr><th>Route<th>Model<th>Evidence"
        for item in report["endpoints"]:
            result = item["result"]
            if "layers" in item:
                body += f'<tr><td>{escape(item["endpoint"])}<td class="{result}">{result}<td>{graph_details(item)}'
                continue
            details = {k: v for k, v in item.items() if k not in ("endpoint", "result")}
            body += f'<tr><td>{escape(item["endpoint"])}<td class="{result}">{result}<td><details><summary>Details</summary><pre>{escape(json.dumps(details, indent=2))}</pre></details>'
        body += "</table>"
    else:
        body += (
            "<pre>" + escape(json.dumps(report["observations"], indent=2)) + "</pre>"
        )
    body += (
        "<h2>Summary</h2><pre>"
        + escape(json.dumps(report.get("counts", {}), indent=2))
        + "</pre>"
    )
    return body + "</html>"


def output(path, data):
    # Do not overwrite an existing artifact or follow a destination symlink.
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with os.fdopen(
        os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
        "w",
        encoding="utf-8",
    ) as stream:
        stream.write(data)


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
    for key in (
        "rails-command",
        "rails-example",
        "go-command",
        "go-package",
        "go-tags",
    ):
        run.add_argument("--" + key)
    for mode in ("compare", "traces", "pixels", "graphs"):
        cmd = commands.add_parser(mode)
        for side in ("left", "right"):
            cmd.add_argument("--" + side, required=True, type=Path)
        cmd.add_argument("--html", type=Path)
        cmd.add_argument("--json", type=Path)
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
        if args.mode == "follow":
            if args.out.exists():
                raise Unsupported("choose a new output directory")
            report, a, b = follow(
                args.left,
                args.right,
                args.endpoint,
                values=args.value,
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
                print(row["endpoint"], row["result"], "HTTP delta", row["http_changes"])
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
                )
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
            output(args.html, report_html(report))
        return 1 if "different" in results else 2 if "unknown" in results else 0
    except Unsupported as exc:
        parser.error(str(exc))
    except (OSError, ValueError):
        parser.error("Check the input format and paths. Output files must be new.")


if __name__ == "__main__":
    raise SystemExit(main())
