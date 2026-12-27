"""Compare endpoint-scoped compiler graphs and ordered request observations."""

from collections import Counter, defaultdict

from .graph_paths import DATA, SERVICES, STAGES, path, read_edges, walk
from .graph_projection import encode, project
from .model import Unsupported, require
from .observation_json import observation_key

__all__ = [
    "DATA",
    "SERVICES",
    "STAGES",
    "Capture",
    "encode",
    "graphs",
    "observed",
    "path",
    "project",
    "read_edges",
    "replay_graph",
    "structural",
    "walk",
]


def structural(a, b, fa, fb):
    left, la = project(a, fa)
    right, lb = project(b, fb)
    layers = {}
    for layer in sorted(
        left.keys() | right.keys() | set(STAGES) | {"dependencies", "control"}
    ):
        x, y = left[layer], right[layer]
        overlap = x.keys() & y.keys()
        differences = {
            key: [x.get(key), y.get(key)]
            for key in sorted(x.keys() | y.keys())
            if x.get(key, {}).get("count") != y.get(key, {}).get("count")
        }
        layers[layer] = {
            "shared": len(overlap),
            "left": len(x),
            "right": len(y),
            "changes": differences,
            "result": "different" if differences else "match" if overlap else "unknown",
        }
    # Absence of structural differences cannot establish behavioral equality.
    return {
        "result": "different"
        if any(v["changes"] for v in layers.values())
        else "unknown",
        "layers": layers,
        "analysis": [la, lb],
    }


class Capture:
    """Record a single serial request. Parents denote dependencies, not timestamps."""

    def __init__(self, request):
        self.nodes = []
        self.edges = []
        self.record("request", request)

    def record(self, kind, value, *parents):
        index = len(self.nodes)
        require(kind in STAGES and value is not None, "missing observation")
        self.nodes.append({"kind": kind, "value": value})
        for parent in parents:
            require(type(parent) is int and 0 <= parent < index, "invalid producer")
            self.edges.append({"from": parent, "to": index, "kind": "data"})
        return index

    def finish(self, response, *parents, coverage):
        self.record("response", response, *parents)
        return {"nodes": self.nodes, "edges": self.edges, "coverage": coverage}


def observed(graph):
    nodes = graph["nodes"]
    kinds = [n["kind"] for n in nodes]
    require(
        kinds[0] == "request"
        and kinds[-1] == "response"
        and kinds.count("request") == kinds.count("response") == 1
        and "application" in kinds,
        "missing request, application or response",
    )
    require(
        all(k in STAGES for k in kinds)
        and all(n.get("value") is not None for n in nodes),
        "missing event value",
    )
    counts = graph.get("coverage", {})
    require(
        all(
            type(counts.get(k)) is int and counts[k] == kinds.count(k) for k in SERVICES
        ),
        "incomplete service capture",
    )
    adj = defaultdict(list)
    links = []
    for a, b, kind, label in read_edges(graph):
        require(a < b and kind in ("control", "data"), "invalid event dependency")
        adj[a].append(b)
        links.append([a, b, kind, label])
    require(len(walk(adj, 0)) == len(nodes), "disconnected events")
    return {
        **{k: [n["value"] for n in nodes if n["kind"] == k] for k in STAGES},
        "order": kinds,
        "dependencies": sorted(links, key=observation_key),
    }


def replay_graph(a, b):
    left, right = observed(a), observed(b)
    require(
        observation_key(left["request"]) == observation_key(right["request"]),
        "different requests",
    )
    layers = {}
    for k, x in left.items():
        y = right[k]
        delta = [
            i
            for i in range(max(len(x), len(y)))
            if observation_key(x[i : i + 1]) != observation_key(y[i : i + 1])
        ]
        layers[k] = {
            "result": "different" if delta else "match",
            "left": len(x),
            "right": len(y),
            "changed_indices": delta,
        }
    return {
        "result": "different"
        if any(v["changed_indices"] for v in layers.values())
        else "match",
        "layers": layers,
    }


def graphs(left, right, endpoints=(), *, runtime=False):
    """Compare selected graph keys or the union. Each graph is one route or one case."""
    require(
        all(isinstance(d, dict) and "graphs" in d for d in (left, right)),
        "expected graph documents",
    )
    a, b = left["graphs"], right["graphs"]
    require(isinstance(a, dict) and isinstance(b, dict), "missing graph maps")
    keys = list(dict.fromkeys(endpoints)) or sorted(a.keys() | b.keys())
    require(keys, "no graphs")
    rows = []
    for key in keys:
        try:
            require(key in a and key in b, "missing graph")
            result = (
                replay_graph(a[key], b[key])
                if runtime
                else structural(
                    a[key],
                    b[key],
                    left.get("routes", {}).get(key, {}),
                    right.get("routes", {}).get(key, {}),
                )
            )
        except Unsupported as err:
            result = {"result": "unknown", "reason": str(err)}
        except (KeyError, TypeError, IndexError, AttributeError, ValueError):
            result = {"result": "unknown", "reason": "invalid graph evidence"}
        rows.append({"endpoint": key, **result})
    layer_counts = defaultdict(Counter)
    names = (
        set(STAGES)
        | {"dependencies"}
        | {layer for row in rows for layer in row.get("layers", {})}
    )
    for row in rows:
        for name in sorted(names):
            layer_counts[name][
                row.get("layers", {}).get(name, {}).get("result", "unknown")
            ] += 1
    return {
        "layer_counts": dict(layer_counts),
        "version": 1,
        "scope": "observed request graph" if runtime else "structural evidence only",
        "counts": dict(Counter(row["result"] for row in rows)),
        "endpoints": rows,
    }
