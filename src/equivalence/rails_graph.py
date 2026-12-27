"""Local source locations and data dependencies for one Rails JSON action."""

from collections import deque
from pathlib import Path

import tree_sitter_ruby
from tree_sitter import Language, Parser

from .model import require


class Evidence:
    def __init__(self, root):
        self.root = Path(root)
        require(
            self.root.is_dir() and not self.root.is_symlink(),
            "expected a Rails directory",
        )
        self.parser = Parser(Language(tree_sitter_ruby.language()))
        self.trees = {}
        self.files = {}
        self.bytes_read = 0
        self.nodes = []
        self.gaps = []
        self.guards = []
        self.types = {}
        self.many = set()
        self.search_sources = {}
        self.fields = {}
        self.alternatives_by_key = {}
        self.optional_values = set()
        self.literal_keys = {}
        self.elements = {}
        self.origins = {}
        self.ambiguous_origins = set()
        self.created = {}
        self.initializers = {}
        self.writes = {}
        self.prefixes = {}
        self.fallbacks = {}
        self.queries = []
        self.outputs = []
        self.path_budget = 4096

    def parse(self, relative, optional=False, *, collect=None):
        """Read only selected Ruby files, never load code or follow symlinks."""
        path = Path(relative)
        require(
            not path.is_absolute()
            and ".." not in path.parts
            and (path.parts[:1] == ("app",) or path == Path("db/schema.rb"))
            and path.suffix in (".rb", ".jbuilder"),
            "invalid application source path",
        )
        if path in self.trees:
            return self.trees[path].root_node
        current = self.root
        for part in path.parts:
            current /= part
            if current.is_symlink():
                self.gap("symlink skipped: " + str(path))
                return None
        if not current.is_file():
            if not optional:
                self.gap("missing source: " + str(path))
            return None
        with current.open("rb") as stream:
            data = stream.read(4 * 1024 * 1024 + 1)
        self.bytes_read += len(data)
        require(
            len(self.trees) < 512 and self.bytes_read <= 32 * 1024 * 1024,
            "source budget exceeded",
        )
        if len(data) > 4 * 1024 * 1024:
            self.gap("oversized source: " + str(path))
            return None
        try:
            content = data.decode("utf8")
        except UnicodeDecodeError:
            self.gap("unsupported encoding: " + str(path))
            return None
        if collect is not None:
            # Give an independent parser the original source, including
            # valid Ruby constructs not recognized by this grammar.
            collect[str(path)] = content
        tree = self.parser.parse(data)
        if tree.root_node.has_error:
            self.gap("source syntax error: " + str(path))
            return None
        self.trees[path] = tree
        self.files[tree.root_node.id] = str(path)
        return tree.root_node

    def location(self, node):
        if node is None:
            return {}
        line = node.start_point.row + 1
        while node.parent is not None:
            node = node.parent
        return {"file": self.files[node.id], "line": line}

    def gap(self, reason, node=None, **scope):
        gap = {"reason": reason, **self.location(node), **scope}
        if gap not in self.gaps and len(self.gaps) < 256:
            self.gaps.append(gap)

    def emit(self, kind, label, node, parents=()):
        require(len(self.nodes) < 12000, "request graph limit exceeded")
        require(
            len(self.outputs) < 512 and len(self.queries) < 512,
            "operation or field limit exceeded",
        )
        key = len(self.nodes)
        guards = self.guards.copy()
        data = []
        for parent in dict.fromkeys(parents):
            if parent is None:
                continue
            if self.nodes[parent]["kind"] == "guard":
                guards.append(parent)
            else:
                data.append(parent)
        item = dict(id=key, kind=kind, label=label, parents=data, **self.location(node))
        if guards:
            item["guards"] = list(dict.fromkeys(guards))
        self.nodes.append(item)
        if kind == "wrapper" and label in ("map", "collect") and len(data) == 1:
            self.elements[key] = (data[0],)
        elif kind in (
            "binding",
            "return",
            "branch",
            "scope",
            "merge",
            "wrapper",
            "argument",
        ):
            if data and all(p in self.many for p in data):
                self.many.add(key)
            if data and all(p in self.search_sources for p in data):
                receivers = {self.search_sources[p] for p in data}
                if len(receivers) == 1:
                    self.search_sources[key] = receivers.pop()
                else:
                    self.gap("ambiguous search receiver", node)
            types = {self.types[p] for p in data if p in self.types}
            if len(types) == 1:
                self.types[key] = types.pop()
            self._inherit_shape(key, node)
            if key in self.types:
                origins = {self.origins.get(p, p) for p in data}
                if len(origins) == 1:
                    self.origins[key] = origins.pop()
                else:
                    # A later write through this alias may affect any origin.
                    self.ambiguous_origins.add(key)
                    if origins.intersection(self.created) or any(
                        record in origins for record, _ in self.writes
                    ):
                        self.gap("ambiguous mutated record", node)
            elif len(types) > 1:
                self.gap("ambiguous record type", node)
            if len(data) == 1 and data[0] in self.prefixes:
                self.prefixes[key] = self.prefixes[data[0]]
                if data[0] in self.fallbacks:
                    self.fallbacks[key] = self.fallbacks[data[0]]
        if kind == "output":
            self.outputs.append(key)
        return key

    def _inherit_shape(self, key, node):
        """Aliases retain their container and guards. Branches may have different keys."""
        item = self.nodes[key]
        data = item["parents"]
        guards = item.get("guards", ())
        if len(data) == 1 and data[0] in self.fields:
            self.fields[key] = self.fields[data[0]]
            if data[0] in self.literal_keys:
                self.literal_keys[key] = self.literal_keys[data[0]]
        if len(data) == 1 and data[0] in self.elements:
            self.elements[key] = self.elements[data[0]]
        if len(data) == 1 and data[0] in self.alternatives_by_key:
            self.alternatives_by_key[key] = self.alternatives_by_key[data[0]]
        if (
            key in self.fields
            or key in self.elements
            or key in self.alternatives_by_key
        ):
            # Expanding a container skips its aliases. Retain their guards
            # without pulling the other fields into every leaf.
            inherited = self.nodes[data[0]].get("guards", ())
            if inherited:
                item["guards"] = list(dict.fromkeys([*guards, *inherited]))
        elif len(data) > 1 and any(
            p in self.fields or p in self.elements or p in self.alternatives_by_key
            for p in data
        ):
            self.gap("ambiguous structured value", node)
            if item["kind"] in ("branch", "merge", "return") and all(
                p in self.fields or p in self.alternatives_by_key for p in data
            ):
                self._merge_write_candidates(key, node, data, guards)

    def _merge_write_candidates(self, key, node, data, guards):
        # Only writes consume these candidates. They do not
        # establish the shape of a JSON object on every path.
        choices = [self.fields.get(p, self.alternatives_by_key.get(p)) for p in data]
        merged = self.alternatives_by_key[key] = {}
        for name in sorted(set().union(*choices)):
            values = [choice.get(name) for choice in choices]
            merged[name] = self.emit("branch", name, node, [*values, *guards])
            if None in values or self.optional_values.intersection(values):
                self.optional_values.add(merged[name])

    def ancestors(self, roots, *, guards=False, skip=()):
        pending = list(roots)
        seen = set()
        while pending:
            key = pending.pop()
            if key is not None and key not in seen and key not in skip:
                seen.add(key)
                pending.extend(self.nodes[key]["parents"])
                if guards:
                    pending.extend(self.nodes[key].get("guards", ()))
        return sorted(seen)

    def input_names(self, ids):
        return sorted(
            {self.nodes[k]["label"] for k in ids if self.nodes[k]["kind"] == "input"}
        )

    def inputs(self, roots, *, guards=False):
        return self.input_names(self.ancestors(roots, guards=guards))

    def argument(self, value):
        ids = self.ancestors([value])
        result = {"node": value, "inputs": self.input_names(ids)}
        # Exclude conditions around the whole call, even if inherited by
        # a nested conditional that chooses this particular argument.
        controls = {g for k in ids for g in self.nodes[k].get("guards", ())}
        guarded = self.input_names(
            self.ancestors(controls, guards=True, skip=set(self.guards))
        )
        if guarded:
            result["guard_inputs"] = guarded
        return result

    def paths(self, output):
        """Show one short data path per input that passed through a DB call.

        Keep distinct states for a direct echo, a database operation, and
        full-text search. A shorter exact lookup can otherwise hide a
        search driven by the same input. Writes follow only one column.
        """
        queue = deque([(output, None, ())])
        seen = set()
        found = {}
        search_paths = {}
        while queue:
            key, via_query, suffix = queue.popleft()
            if (key, via_query) in seen:
                continue
            seen.add((key, via_query))
            node = self.nodes[key]
            path = (key, *suffix)
            if len(path) > 128 or not self.path_budget:
                self.gap("input path limit exceeded")
                break
            if node["kind"] == "input" and via_query:
                name = node["label"]
                if name not in found:
                    found[name] = list(path)
                    self.path_budget -= 1
                if via_query == "search" and name not in search_paths:
                    search_paths[name] = list(path)
                    if search_paths[name] != found[name]:
                        self.path_budget -= 1
            if "write" in node:
                path = (node["write"], *path)
                via_query = via_query or "query"
            if node["kind"] == "query":
                if key in self.search_sources and node["label"] == "search":
                    via_query = "search"
                else:
                    via_query = via_query or "query"
            for parent in node["parents"]:
                queue.append((parent, via_query, path))
        return found, {k: v for k, v in search_paths.items() if v != found[k]}

    def summary(self, route):
        outputs = []
        for key in self.outputs:
            ids = self.ancestors([key])
            controls = {g for k in ids for g in self.nodes[k].get("guards", ())}
            paths, extra = self.paths(key)
            outputs.append(
                {
                    "node": key,
                    "field": self.nodes[key]["label"],
                    "inputs": self.inputs([key]),
                    "guard_inputs": self.inputs(controls, guards=True),
                    "paths": paths,
                    **({"search_paths": extra} if extra else {}),
                    "queries": sorted(
                        {k for k in ids if self.nodes[k]["kind"] == "query"}
                        | {
                            self.nodes[k]["write"]
                            for k in ids
                            if "write" in self.nodes[k]
                        }
                    ),
                }
            )
        if not outputs:
            self.gap("no JSON response fields resolved")
        if not self.queries:
            self.gap("no supported database operations resolved")
        return {
            "route": route,
            "result": "unknown" if self.gaps else "traced",
            "queries": self.queries,
            "outputs": outputs,
            "nodes": self.nodes,
            "gaps": self.gaps,
        }
