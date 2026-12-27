"""Project reachable operations and the paths connecting their evidence."""

import json
from collections import defaultdict, deque

from .graph_paths import DATA, path, read_edges, walk
from .model import require


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)


class _Projection:
    """Track where inputs, service results and observable effects meet."""

    def __init__(self, nodes, reached, aliases):
        self.nodes = nodes
        self.reached = reached
        self.aliases = aliases
        self.evidence = defaultdict(dict)
        self.starts = defaultdict(list)
        self.ends = defaultdict(list)
        self._boundaries()

    def add(self, layer, key, trail, loc=None):
        record = self.evidence[layer].setdefault(
            key, {"count": 0, "path": trail, "location": loc}
        )
        record["count"] += 1

    def _boundaries(self):
        for i in self.reached:
            node = self.nodes[i]
            loc = node.get("loc")
            for key in sorted(set(node.get("inputs", []))):
                key = self.aliases.get(key, key)
                self.starts[i].append("input." + key)
                self.add("request", key, [i], loc)
            if node["kind"] == "branch":
                self.add("guards", node["text"], [i], loc)
                self.ends[i].append("branch")
            for effect in node.get("effects", []):
                self.ends[i].append(effect)
                self.starts[i].append(effect)
                self.add("operations", effect, path(self.reached, i), loc)
                self.add(effect, node["text"], [i], loc)
                if effect == "redis" and node.get("outcome"):
                    self.add(
                        "redis_outcomes", node["text"] + " " + node["outcome"], [i], loc
                    )
                if node.get("fingerprint"):
                    self.add(effect + "_arguments", node["fingerprint"], [i], loc)
            if node.get("filter"):
                self.add("search_filters", node["text"], [i], loc)
                self.ends[i].append("search_filter")
            if node.get("search_builder"):
                self.add("search", node["text"], [i], loc)
            for code in node.get("responses", []):
                self.ends[i].append("http." + str(code))
                self.add("response", str(code), path(self.reached, i), loc)

    def branches(self, control, choices):
        # Preserve branch polarity even if the two arms have the same set of nodes.
        for i, arms in choices.items():
            if i not in self.reached or len(arms) < 2:
                continue
            routes = [walk(control, b) for _, b in arms]
            common = set.intersection(*(set(route) for route in routes))
            for (label, _), route in zip(arms, routes, strict=True):
                for j in route.keys() - common:
                    for sink in self.ends.get(j, ()):
                        if sink != "branch":
                            self.add(
                                "branches",
                                encode([self.nodes[i].get("text", ""), label, sink]),
                                [i, *path(route, j)],
                                self.nodes[i].get("loc"),
                            )

    def dependencies(self, data):
        # Stop at each service boundary. Its result starts a new path.
        local = {
            i: [j for j in targets if j in self.reached]
            for i, targets in data.items()
            if i in self.reached
        }
        # Compose only through the very same SQL node. Matching layer names
        # alone cannot connect a search to an unrelated response.
        bridges = {}
        expressions = set(local) | self.ends.keys()
        responses = []
        for i, sources in self.starts.items():
            prev = {i: None}
            todo = deque([i])
            while todo:
                j = todo.popleft()
                expressions.add(j)
                for source in sources:
                    for sink in self.ends.get(j, ()):
                        if source != sink or i != j:
                            if source == "search" and sink == "mysql":
                                bridges.setdefault(j, path(prev, j))
                            if source == "mysql" and sink.startswith("http."):
                                responses.append((i, sink, path(prev, j)))
                            self.add(
                                "dependencies",
                                source + " → " + sink,
                                path(prev, j),
                                self.nodes[j].get("loc"),
                            )
                if i != j and self.nodes[j].get("effects"):
                    continue
                for k in local.get(j, ()):
                    if k not in prev:
                        prev[k] = j
                        todo.append(k)
        for sql, sink, trail in responses:
            if sql in bridges:
                self.add(
                    "chains",
                    "search → mysql → " + sink,
                    bridges[sql][:-1] + trail,
                    self.nodes[trail[-1]].get("loc"),
                )
        for i in self.reached:
            node = self.nodes[i]
            if node["kind"] != "parameter" and node.get("text") and i in expressions:
                self.add("expressions", node["text"], [i], node.get("loc"))

    def annotations(self, facts, executed):
        if executed:
            # A serial trace records a single realized order.
            order = []
            for i in sorted(self.reached):
                node = self.nodes[i]
                if node["kind"] == "enter":
                    self.add("application", node["text"], [i], node.get("loc"))
                for effect in node.get("effects", []):
                    order.append(effect)
                    self.add("control", f"{len(order)} {effect}", [i], node.get("loc"))
        for key, paths in facts.get("data_flow", {}).items():
            for item in paths:
                if item["source"] in self.reached and item["target"] in self.reached:
                    self.add("application", key, item["path"], item.get("loc"))
        for layer, key in (
            ("declared_inputs", "inputs"),
            ("sql", "queries"),
            ("tables", "tables"),
            ("cache_config", "cache_details"),
        ):
            for value, loc in facts.get(key, {}).items():
                self.add(layer, value, [], loc)
        for name, op in facts.get("search_ops", {}).items():
            self.add(
                "search_filters",
                self.aliases.get(name, name) + " " + op["op"],
                [],
                op.get("loc"),
            )
        for key, paths in facts.get("control_flow", {}).items():
            for item in paths:
                if item["source"] in self.reached and item["target"] in self.reached:
                    self.add("control", key, item["path"], item.get("loc"))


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
    projection = _Projection(nodes, reached, facts.get("path_aliases", {}))
    projection.branches(control, choices)
    projection.dependencies(data)
    projection.annotations(facts, graph.get("executed"))
    return projection.evidence, {
        "nodes": len(nodes),
        "reachable": len(reached),
        "excluded_edges": inferred,
        "unresolved": len(facts.get("unknown", {})),
    }
