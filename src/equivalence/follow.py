"""One endpoint selection drives both native test runners and graph construction."""

import base64
import hashlib
import json
import re
from collections import Counter
from decimal import Decimal, InvalidOperation
from urllib.parse import unquote_plus, urlsplit

from .execute import go_run, rails_run
from .flow import Execution, RubySites
from .graphs import graphs, project
from .model import require
from .rails_evidence import complete as complete_rails


def query_cases(path, key):
    require(re.fullmatch(r"[a-zA-Z0-9_-]+", key), "expected a simple query key")
    query = urlsplit(path).query
    for part in query.split("&"):
        field = unquote_plus(part.partition("=")[0])
        require(
            field != key and not field.startswith(key + "["),
            "remove the probed field from the endpoint",
        )
    yield path
    # Keep the pairs in wire order, including repeated equal values.
    for values in (
        ("",),
        ("3",),
        ("3", "7"),
        ("7", "3"),
        ("3", "3"),
        ("3x",),
        ("-1",),
        ("2147483647",),
        ("2147483648",),
        ("-2147483649",),
        ("9223372036854775808",),
        ("-9223372036854775809",),
    ):
        yield path + ("&" if query else "?") + "&".join(f"{key}={x}" for x in values)


def expand(endpoints, values, probe_query=None):
    paths = {}
    for endpoint in endpoints:
        path = endpoint.removeprefix("GET ")
        require(
            path.isascii()
            and path.startswith("/")
            and not path.startswith("//")
            and re.fullmatch(r"[/\w{}?=:&.%+\[\]~-]+", path),
            "expected a local GET path",
        )
        uri = urlsplit(path)
        pattern = re.compile(r"(?<=/)(?::\w+|\{\w+\})(?=/|$)")
        for value in values or ["1"]:
            require(
                re.fullmatch(r"[a-zA-Z0-9_-]+", value), "expected one simple path value"
            )
            rendered = pattern.sub(value, uri.path)
            require(
                not re.search(r"[{}:]", rendered)
                and all(p not in (".", "..") for p in rendered.split("/")),
                "invalid path template",
            )
            case = rendered + ("?" + uri.query if uri.query else "")
            if probe_query is None:
                paths[case] = None
            else:
                paths.update(dict.fromkeys(query_cases(case, probe_query)))
            require(len(paths) <= 32, "select at most 32 GET cases")
    require(paths, "select at least one GET case")
    return list(paths)


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def canonical_json(value):
    # Tag containers to keep encoded numbers distinct from user arrays.
    if isinstance(value, dict):
        return ["object", [(k, canonical_json(v)) for k, v in sorted(value.items())]]
    if isinstance(value, list):
        return ["array", [canonical_json(v) for v in value]]
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("invalid JSON number")
        if not value:
            return ["number", 0]
        sign, digits, exponent = value.as_tuple()
        end = len(digits)
        while digits[end - 1] == 0:
            end -= 1
        return ["number", sign, digits[:end], exponent + len(digits) - end]
    return value


def response(record):
    body = base64.b64decode(record["body"] or "", validate=True)
    wire = hashlib.sha256(body).hexdigest()
    try:
        value = json.loads(
            body,
            parse_float=Decimal,
            parse_int=Decimal,
            parse_constant=Decimal,
            object_pairs_hook=unique_object,
        )
        canonical = b"json\0" + json.dumps(canonical_json(value)).encode()
    except (ValueError, RecursionError, InvalidOperation):
        canonical = b"raw\0" + body
    return {
        "status": record["status"],
        "location": record["location"] or "",
        "body": hashlib.sha256(canonical).hexdigest(),
    }, wire


def extract(records, paths, ruby=None):
    require([x["path"] for x in records] == paths, "incomplete runner output")
    result = {}
    for r in records:
        label = "GET " + r["path"]
        graph = Execution(ruby).build(r)
        graph["observations"] = r.get("observations") or []
        if ruby is not None or "notifications" in r or "callbacks" in r:
            graph["dispatch"] = r.get("dispatch")
            graph["callbacks"] = r.get("callbacks")
            graph["notifications"] = r.get("notifications")
            statements = sum(e["phase"] == "mysql" for e in r["events"] or [])
            if not complete_rails(r, statements, 0):
                graph["limits"]["incomplete_rails"] = 1
        graph["calls"] = [
            {k: event[k] for k in ("phase", "text", "file", "line") if k in event}
            for event in r["events"] or []
            if event["phase"] in ("enter", "raise")
        ]
        graph["http"], graph["wire_digest"] = response(r)
        if not r["pattern"] or not r["events"]:
            graph["limits"]["missing_handler"] = 1
        result[label] = graph
    return {"graphs": result}


def details(graph):
    nodes = graph["nodes"]
    layers, _ = project(graph, {})
    return {
        "handler": graph["handler"],
        "http": graph["http"],
        "limits": graph["limits"],
        "observations": graph.get("observations", []),
        "calls": graph.get("calls", []),
        **({"dispatch": graph["dispatch"]} if "dispatch" in graph else {}),
        **({"callbacks": graph["callbacks"]} if "callbacks" in graph else {}),
        **(
            {"notifications": graph["notifications"]}
            if "notifications" in graph
            else {}
        ),
        "edge_counts": dict(Counter(e["kind"] for e in graph["edges"])),
        "service_counts": dict(
            Counter(kind for n in nodes for kind in n.get("effects", []))
        ),
        "chains": {
            k: [
                {"node": j, "kind": nodes[j]["kind"], "label": nodes[j]["text"][:96]}
                for j in v["path"]
            ]
            for k, v in layers["chains"].items()
        },
        "paths": {
            k: v["path"]
            for layer in ("dependencies", "chains")
            for k, v in layers[layer].items()
        },
    }


def query_reads(pair, key):
    # Read observations say nothing about a conversion's origin. Do not join
    # them on equal values, nor guess what a custom parser would have read.
    readings = []
    for graph in pair:
        values = {
            event["value"]
            for event in graph.get("observations", [])
            if event["op"] == "read" and event["key"] == key
        }
        if len(values) != 1 or None in values:
            return "unknown"
        readings.append(values.pop())
    return "match" if readings[0] == readings[1] else "different"


def compare_executions(a, b, probe_query=None):
    report = graphs(a, b)
    report["scope"] = (
        "Executed GET slices. Structural deltas are not behavioral proofs."
    )
    for row in report["endpoints"]:
        pair = [side["graphs"][row["endpoint"]] for side in (a, b)]
        row["execution"] = [details(g) for g in pair]
        incomplete = any(
            any(
                name in g["limits"]
                for name in ("missing_handler", "partial_capture", "incomplete_stack")
            )
            for g in pair
        )
        if incomplete:
            row.update(result="unknown", reason="incomplete execution")
        if any("incomplete_rails" in graph["limits"] for graph in pair):
            row.update(result="unknown", reason="unverified Rails callbacks or effects")
        if probe_query is not None:
            row["query"] = {
                "key": probe_query,
                "reads": "unknown" if incomplete else query_reads(pair, probe_query),
            }
        row["http_changes"] = [
            k for k in pair[0]["http"] if pair[0]["http"][k] != pair[1]["http"][k]
        ]
        row["wire_equal"] = pair[0]["wire_digest"] == pair[1]["wire_digest"]
        row["http_result"] = "unknown" if incomplete else "match"
        if row["http_changes"]:
            row["http_result"] = "different"
            row["result"] = "different"
    report["counts"] = dict(Counter(r["result"] for r in report["endpoints"]))
    report["http_counts"] = dict(Counter(r["http_result"] for r in report["endpoints"]))
    return report


def follow(
    left,
    right,
    endpoints,
    *,
    values=(),
    probe_query=None,
    rails_command=None,
    rails_example=None,
    go_command=None,
    go_package=None,
    go_tags=None,
):
    """Execute trusted test apps. Return comparison plus both self-contained slices."""
    paths = expand(endpoints, values, probe_query)
    a = extract(
        rails_run(left, paths, rails_command, rails_example), paths, RubySites(left)
    )
    b = extract(go_run(right, paths, go_command, go_package, go_tags), paths)
    return compare_executions(a, b, probe_query), a, b
