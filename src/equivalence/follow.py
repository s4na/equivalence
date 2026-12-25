"""One endpoint selection drives both native test runners and graph construction."""

import base64
import hashlib
import json
import re
from collections import Counter
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

from .execute import go_run, rails_run
from .flow import Execution, RubySites
from .graphs import graphs, project
from .model import require


def expand(endpoints, values):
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
            paths[case] = None
    require(0 < len(paths) <= 32, "select between one and 32 GET cases")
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


def compare_executions(a, b):
    report = graphs(a, b)
    report["scope"] = (
        "Executed GET slices. Structural deltas are not behavioral proofs."
    )
    for row in report["endpoints"]:
        pair = [side["graphs"][row["endpoint"]] for side in (a, b)]
        row["execution"] = [details(g) for g in pair]
        if any(
            any(
                name in g["limits"]
                for name in ("missing_handler", "partial_capture", "incomplete_stack")
            )
            for g in pair
        ):
            row.update(result="unknown", reason="incomplete execution")
        row["http_changes"] = [
            k for k in pair[0]["http"] if pair[0]["http"][k] != pair[1]["http"][k]
        ]
        row["wire_equal"] = pair[0]["wire_digest"] == pair[1]["wire_digest"]
        if row["http_changes"]:
            row["result"] = "different"
    report["counts"] = dict(Counter(r["result"] for r in report["endpoints"]))
    return report


def follow(
    left,
    right,
    endpoints,
    *,
    values=(),
    rails_command=None,
    rails_example=None,
    go_command=None,
    go_package=None,
    go_tags=None,
):
    """Execute trusted test apps. Return comparison plus both self-contained slices."""
    paths = expand(endpoints, values)
    a = extract(
        rails_run(left, paths, rails_command, rails_example), paths, RubySites(left)
    )
    b = extract(go_run(right, paths, go_command, go_package, go_tags), paths)
    return compare_executions(a, b), a, b
