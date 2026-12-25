"""Compare endpoint-scoped compiler graphs and ordered request observations."""

import json
from collections import Counter, defaultdict, deque

from .model import Unsupported, require
from .runtime import observation_key

SERVICES = ("mysql", "search", "cache")
STAGES = ("request", "application", *SERVICES, "response")
DATA = {"argument", "data", "result", "member"}


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)


def read_edges(graph):
    size = len(graph["nodes"])
    require(size > 0, "empty graph")
    for link in graph["edges"]:
        a, b = link["from"], link["to"]
        require(all(type(i) is int and 0 <= i < size for i in (a, b)), "invalid edge")
        yield a, b, link["kind"], link.get("label", "")


def walk(adj, start):
    prev = {start: None}
    queue = deque([start])
    while queue:
        pos = queue.popleft()
        for dest in adj.get(pos, ()):
            if dest not in prev:
                prev[dest] = pos
                queue.append(dest)
    return prev


def path(prev, end):
    trail = [end]
    while prev[trail[-1]] is not None:
        trail.append(prev[trail[-1]])
    return trail[::-1]


def project(graph, facts):
    """Keep reachability evidence separate from syntax and speculative links."""
    nodes = graph["nodes"]
    root = graph["entry"]
    require(type(root) is int and 0 <= root < len(nodes), "no handler entry")
    control, data = defaultdict(list), defaultdict(list)
    choices = defaultdict(list)
    inferred = 0
    for a, b, kind, label in read_edges(graph):
        if kind in ("control", "call"):
            control[a].append(b)
            if kind == "control":
                choices[a].append((label, b))
        elif kind in DATA:
            data[a].append(b)
        else:
            inferred += 1
    reached = walk(control, root)
    evidence = defaultdict(dict)
    aliases = facts.get("path_aliases", {})

    def add(layer, key, trail, loc=None):
        record = evidence[layer].setdefault(
            key, {"count": 0, "path": trail, "location": loc}
        )
        record["count"] += 1

    ends = defaultdict(list)
    starts = defaultdict(list)
    for i in reached:
        node = nodes[i]
        loc = node.get("loc")
        for key in sorted(set(node.get("inputs", []))):
            key = aliases.get(key, key)
            starts[i].append("input." + key)
            add("request", key, [i], loc)
        if node["kind"] == "branch":
            add("guards", node["text"], [i], loc)
            ends[i].append("branch")
        for effect in node.get("effects", []):
            ends[i].append(effect)
            starts[i].append(effect)
            add("operations", effect, path(reached, i), loc)
            add(effect, node["text"], [i], loc)
            if effect == "redis" and node.get("outcome"):
                add("redis_outcomes", node["text"] + " " + node["outcome"], [i], loc)
            if node.get("fingerprint"):
                add(effect + "_arguments", node["fingerprint"], [i], loc)
        if node.get("filter"):
            add("search_filters", node["text"], [i], loc)
            ends[i].append("search_filter")
        if node.get("search_builder"):
            add("search", node["text"], [i], loc)
        for code in node.get("responses", []):
            ends[i].append("http." + str(code))
            add("response", str(code), path(reached, i), loc)
    # Preserve branch polarity even if the two arms have the same set of nodes.
    for i, arms in choices.items():
        if i not in reached or len(arms) < 2:
            continue
        routes = [walk(control, b) for _, b in arms]
        common = set.intersection(*(set(route) for route in routes))
        for (label, _), route in zip(arms, routes, strict=True):
            for j in route.keys() - common:
                for sink in ends.get(j, ()):
                    if sink != "branch":
                        add(
                            "branches",
                            encode([nodes[i].get("text", ""), label, sink]),
                            [i, *path(route, j)],
                            nodes[i].get("loc"),
                        )
    # Stop at each service boundary. Its own result starts a new slice.
    local = {
        i: [j for j in targets if j in reached]
        for i, targets in data.items()
        if i in reached
    }
    # Compose only through the very same SQL node. Matching layer names
    # alone cannot connect a search to an unrelated response.
    bridges = {}
    responses = []
    for i, sources in starts.items():
        prev = {i: None}
        todo = deque([i])
        while todo:
            j = todo.popleft()
            for source in sources:
                for sink in ends[j]:
                    if source != sink or i != j:
                        if source == "search" and sink == "mysql":
                            bridges.setdefault(j, path(prev, j))
                        if source == "mysql" and sink.startswith("http."):
                            responses.append((i, sink, path(prev, j)))
                        add(
                            "dependencies",
                            source + " → " + sink,
                            path(prev, j),
                            nodes[j].get("loc"),
                        )
            if i != j and nodes[j].get("effects"):
                continue
            for k in local.get(j, ()):
                if k not in prev:
                    prev[k] = j
                    todo.append(k)
    for sql, sink, trail in responses:
        if sql in bridges:
            add(
                "chains",
                "search → mysql → " + sink,
                bridges[sql][:-1] + trail,
                nodes[trail[-1]].get("loc"),
            )
    for i in reached:
        node = nodes[i]
        if (
            node["kind"] != "parameter"
            and node.get("text")
            and (i in local or i in ends or node.get("responses"))
        ):
            add("expressions", node["text"], [i], node.get("loc"))
    if graph.get("executed"):
        # A serial trace records one realized order, not alternative CFG arms.
        order = []
        for i in sorted(reached):
            node = nodes[i]
            if node["kind"] == "enter":
                add("application", node["text"], [i], node.get("loc"))
            for effect in node.get("effects", []):
                order.append(effect)
                add("control", f"{len(order)} {effect}", [i], node.get("loc"))
    for key, paths in facts.get("data_flow", {}).items():
        for item in paths:
            if item["source"] in reached and item["target"] in reached:
                add("application", key, item["path"], item.get("loc"))
    for layer, key in (
        ("declared_inputs", "inputs"),
        ("sql", "queries"),
        ("tables", "tables"),
        ("cache_config", "cache_details"),
    ):
        for value, loc in facts.get(key, {}).items():
            add(layer, value, [], loc)
    for name, op in facts.get("search_ops", {}).items():
        add(
            "search_filters",
            aliases.get(name, name) + " " + op["op"],
            [],
            op.get("loc"),
        )
    for key, paths in facts.get("control_flow", {}).items():
        for item in paths:
            if item["source"] in reached and item["target"] in reached:
                add("control", key, item["path"], item.get("loc"))
    return evidence, {
        "nodes": len(nodes),
        "reachable": len(reached),
        "excluded_edges": inferred,
        "unresolved": len(facts.get("unknown", {})),
    }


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
