"""Render local reports using only the supplied comparison results."""

import json
from collections import Counter
from html import escape

from .flows import timeline_calls
from .races import service_view


def graph_details(item):
    parts = []
    if "execution" in item:
        parts.append(
            "<p>HTTP · "
            + escape(item.get("http_result", "unknown"))
            + " · changes · "
            + escape(", ".join(item["http_changes"]) or "none")
            + "</p>"
        )
        if "query" in item:
            parts.append(
                "<p>Parameter reads · "
                + escape(item["query"]["key"])
                + " · "
                + escape(item["query"]["reads"])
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


def variation_table(rows, pair):
    """Summarize measured changes. Keep complete JSON pointers in each case."""
    lines = []
    for index, row in enumerate(rows):
        if row["layers"].get("links", {}).get("result") != "match":
            continue
        links = pair[0][row["case"]]["links"]
        for key, paths in links.items():
            if not key.startswith("vary.") or not isinstance(paths, list):
                continue
            lines.append(f'<tr><td><a href="#flow-{index}">{escape(key[5:])}</a>')
            for prefix, depth in (
                ("/search/query/", 6),
                ("/search/result/", 1),
                ("/mysql/", 1),
                ("/http/body/", 3),
            ):
                values = {
                    "/".join(path[len(prefix) :].split("/")[:depth])
                    for path in paths
                    if isinstance(path, str) and path.startswith(prefix)
                }
                lines.append("<td>" + (escape(", ".join(sorted(values))) or "—"))
    if not lines:
        return ""
    return (
        "<h2>Vary one input</h2><p>Changed fields shared by both runs. "
        "Select an input to inspect the request and all observed paths.</p>"
        "<table><tr><th>Input<th>Search query<th>Hits<th>MySQL scopes<th>Response"
        + "".join(lines)
        + "</table>"
    )


def _sequence(record):
    """Expand each verified ordinal with its call, for human review."""
    steps = []
    positions = Counter()
    labels = timeline_calls(record)
    for service in record["timeline"]["events"]:
        index = positions[service]
        positions[service] += 1
        steps.append(f"{service}[{index}] {labels[service][index]}")
    return steps


def flow_details(rows, pair):
    def show(value):
        return (
            "<pre>"
            + escape(json.dumps(value, indent=2, ensure_ascii=False, default=str))
            + "</pre>"
        )

    parts = [variation_table(rows, pair), "<h2>Execution details</h2>"]
    for index, row in enumerate(rows):
        case = row["case"]
        a, b = (side.get(case, {}) for side in pair)
        passed = (
            row["result"] == "match"
            and row.get("contract", {}).get("result", "match") == "match"
            and (
                "publication" not in row
                or all(
                    row["publication"][side]["result"] == "match"
                    for side in ("left", "right")
                )
            )
        )
        opened = "" if passed else " open"
        contract = ""
        if "contract" in row:
            outcome = row["contract"]["result"]
            style = "different" if outcome == "violation" else outcome
            contract = f' · <span class="{style}">Contract · {escape(outcome)}</span>'
        parts.append(
            f'<details id="flow-{index}"{opened}><summary class="{row["result"]}">{escape(case)} · {row["result"]}{contract}</summary>'
        )
        parts.append(f"<p>Impact · {escape(row['impact'])}</p>")
        for title, names in (
            ("Not recorded on either side", row["not_recorded"]),
            ("Incomplete", row["gaps"]),
        ):
            if names:
                parts.append(f"<p>{title} · {escape(', '.join(names))}</p>")
        parts.append(show(a.get("scenario", a.get("batch", a.get("request")))))
        if "rails" in row:
            parts.append(
                "<details><summary>Rails callbacks, dynamic calls and notifications</summary>"
                + show(row["rails"])
                + "</details>"
            )
        if "publication" in row:
            parts.append("<b>Publication contract</b>" + show(row["publication"]))
        if "contract" in row:
            parts.append("<b>Case contract</b>" + show(row["contract"]))
        if "bindings" in a or "bindings" in b:
            parts.append(
                "<details><summary>SQL bind diagnostics</summary>"
                + show({"left": a.get("bindings"), "right": b.get("bindings")})
                + "</details>"
            )
        if "variation" in row:
            parts.append("<b>Changes from the baseline in each application</b>")
            parts.append(show(row["variation"]))
        if "reason" in row:
            parts.append(
                escape(row["reason"])
                + show(b.get("scenario", b.get("batch", b.get("request"))))
            )
        for key, layer in row["layers"].items():
            status = layer["result"]
            opened = "" if status == "match" else " open"
            parts.append(
                f'<details{opened}><summary class="{status}">{escape(key)} · {status}</summary>'
            )
            if "scenario" in a and key in ("redis", "search") and status != "unknown":
                for title, record in (("Left", a), ("Right", b)):
                    parts.append(f"<b>{title}</b>" + show(service_view(record, key)))
            elif key == "races":
                for title, record in (("Left", a), ("Right", b)):
                    parts.append(f"<b>{title}</b>" + show(record))
            elif key == "timeline" and status != "unknown":
                for title, record in (("Left", a), ("Right", b)):
                    parts.append(f"<b>{title}</b>" + show(_sequence(record)))
            elif status == "match":
                parts.append(show(a[key]))
            else:
                for key_list in ("paths", "reasons"):
                    if layer.get(key_list):
                        parts.append(show(layer[key_list]))
                for title, record in (("Left", a), ("Right", b)):
                    parts.append(f"<b>{title}</b>" + show(record.get(key)))
            parts.append("</details>")
        parts.append("</details>")
    return "".join(parts)


def report_html(report, flow_pair=None):
    body = """<!doctype html><html lang=en><meta charset=utf-8><title>Equivalence</title>
<style>body{max-width:70rem;margin:4% auto;padding:0 1rem;font:16px/1.5 system-ui;color:#142d42}
table{width:100%;border-collapse:collapse}th,td{padding:.7rem;border-bottom:1px solid #ccc;text-align:left}
th{background:#eef3f8}pre{white-space:pre-wrap;overflow-wrap:anywhere}.different{color:#ac2222}.equivalent,.match{color:#006443}details details{padding-left:1.2rem}details:target{background:#f2f7fd}
.unknown{color:#7d5400}summary{cursor:pointer}details{margin:.45rem 0}td{vertical-align:top;overflow-wrap:anywhere}</style><h1>Equivalence</h1>"""
    body += "<p>" + escape(report["scope"]) + "</p>"
    if "layer_counts" in report:
        body += "<h2>Cases by layer</h2><table><tr><th>Layer<th>Match<th>Different<th>Unknown"
        for name, counts in report["layer_counts"].items():
            body += f"<tr><td>{escape(name)}" + "".join(
                f"<td>{counts.get(k, 0)}" for k in ("match", "different", "unknown")
            )
        body += "</table>"
    if "accuracy" in report:
        score = report["accuracy"]
        body += "<h2>Labeled observations</h2><table><tr><th>Layer<th>Precision<th>Recall<th>False positive rate<th>Unknown"
        for name, stats in [("Overall", score["overall"]), *score["layers"].items()]:
            body += "<tr><td>" + escape(name)
            for key in ("precision", "recall", "false_positive_rate", "unknown_rate"):
                rate = stats[key]
                body += (
                    f"<td>{rate['numerator']}/{rate['denominator']}"
                    if rate["denominator"]
                    else "<td>—"
                )
        body += (
            "</table><pre>" + escape(json.dumps(score["mistakes"], indent=2)) + "</pre>"
        )
    if flow_pair:
        if "contract_counts" in report:
            body += (
                "<h2>Contracts</h2><p>"
                + escape(json.dumps(report["contract_counts"]))
                + "</p>"
            )
        body += (
            "<h2>Impact</h2><p>" + escape(json.dumps(report["impact_counts"])) + "</p>"
        )
        body += "<p>Behavior includes external effects and service calls. Implementation differences still require review. Match covers recorded layers only.</p>"
        body += flow_details(report["observations"], flow_pair)
    elif "endpoints" in report:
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
