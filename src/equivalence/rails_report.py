"""Present a single-app source trace separately from runtime comparisons."""

from html import escape

from .model import require
from .rails_trace import trace_rails


def source_report(root, endpoints, wrappers=(), assignments=()):
    require(1 <= len(endpoints) <= 32, "select between one and 32 Rails actions")
    assigns = {}
    for option in assignments:
        name, _, variable = option.partition("=")
        require(name not in assigns, "duplicate helper assignment")
        assigns[name] = variable
    return {
        "version": 1,
        "scope": "Static Rails JSON candidates. Calls may be lazy or conditional. No execution or equivalence proof.",
        "endpoints": [
            trace_rails(root, endpoint, wrappers=wrappers, assigns=assigns)
            for endpoint in endpoints
        ],
    }


def _location(node):
    return f"{escape(node['file'])}:{node['line']}" if "file" in node else ""


def _table(row, index):
    nodes = row["nodes"]
    used = {q for item in row["outputs"] for q in item["queries"]}

    def links(keys):
        return " ".join(f'<a href="#e{index}n{key}">{key}</a>' for key in keys)

    def paths(out):
        for name, ids in (*out["paths"].items(), *out.get("search_paths", {}).items()):
            calls = [
                escape(nodes[k]["label"]) for k in ids if nodes[k]["kind"] == "query"
            ]
            yield f"<details><summary>{escape(name)} → {' → '.join(calls)}</summary>{links(ids)}</details>"

    def cells(items):
        return "<tr>" + "".join(f"<td>{s}</td>" for s in items) + "</tr>"

    def labels(names):
        return escape(", ".join(names)) or "—"

    yield "<h3>Response fields</h3><table><tr><th>JSON pattern<th>Inputs<th>Guard inputs<th>Paths through queries<th>Database nodes<th>Output</tr>"
    for out in row["outputs"]:
        yield cells(
            [
                escape(out["field"] or "(root)"),
                labels(out["inputs"]),
                labels(out["guard_inputs"]),
                "".join(paths(out)),
                links(out["queries"]),
                links([out["node"]]),
            ]
        )
    yield "</table><h3>Database and search candidates</h3>"
    yield "<p>Operations outside the returned data paths appear last. Guards are shown separately from value dependencies.</p>"
    yield "<table><tr><th>Node<th>Operation<th>Argument ← input<th>Receiver inputs<th>Location</tr>"
    for q in sorted(row["queries"], key=lambda q: q["node"] not in used):
        args = [
            escape(name)
            + " ← "
            + labels(value["inputs"])
            + (
                " (guards " + labels(value["guard_inputs"]) + ")"
                if value.get("guard_inputs")
                else ""
            )
            for name, value in q["arguments"].items()
        ]
        if q.get("index"):
            args.append("index = " + escape(q["index"]))
        args.extend(escape(k + " = " + v) for k, v in q.get("enum", {}).items())
        yield cells(
            [
                links([q["node"]]),
                escape(q["model"] + "." + q["operation"]),
                "<br>".join(args),
                labels(q["receiver_inputs"]),
                _location(nodes[q["node"]]),
            ]
        )
    yield "</table><h3>Unresolved or assumed</h3><ul>"
    for item in row["gaps"]:
        yield "<li>" + escape(item["reason"]) + " " + _location(item) + "</li>"
    yield "</ul><h3>Dependencies</h3><table><tr><th>Node<th>Kind<th>Name<th>Uses<th>Guards<th>Write<th>Location</tr>"
    for n in nodes:
        yield cells(
            [
                f'<span id="e{index}n{n["id"]}">{n["id"]}</span>',
                escape(n["kind"]),
                escape(n["label"]),
                links(n["parents"]),
                links(n.get("guards", ())),
                links([n["write"]]) if "write" in n else "",
                _location(n),
            ]
        )
    yield "</table>"


def source_html(report):
    parts = [
        """<!doctype html><html lang="en"><meta charset="utf-8"><title>Rails source paths</title>
<style>body{font:15px system-ui;color:#152639;margin:2rem}table{border-collapse:collapse;width:100%}
td,th{border:1px solid #d5e0e4;padding:.45rem;text-align:left;overflow-wrap:anywhere}
th{background:#eff5f9;position:sticky;top:0}span{scroll-margin-top:6em}tr:has(:target){background:#ffecad}
a{color:#105793}summary{font-size:1.2rem;cursor:pointer;margin:1em 0}</style><h1>Rails source paths</h1>""",
        escape(report["scope"]),
    ]
    for index, row in enumerate(report["endpoints"], 1):
        route = row["route"]
        name = (
            f"{route['pattern']} → {route['controller']}#{route['action']} · config/routes.rb:{route['line']}"
            if route
            else "Unresolved endpoint"
        )
        parts.append(
            f"<details open><summary>{index}. {escape(name)} · {row['result']}</summary>"
        )
        parts.append(
            "<p>Assumed transparent blocks and helper assignments · "
            + escape(str(row["assumed_transparent"]))
            + " "
            + escape(str(row["assumed_assignments"]))
            + "</p>"
        )
        parts.extend(_table(row, index))
        parts.append("</details>")
    return "".join(parts) + "</html>"
