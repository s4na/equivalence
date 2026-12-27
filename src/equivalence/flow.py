"""Reconstruct executed definitions and uses. Time order never implies a data edge."""

import hashlib
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import tree_sitter_ruby
from tree_sitter import Language, Parser

from .discovery import field as child
from .discovery import text, walk
from .graph_paths import SERVICES


class RubySites:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.cache = {}
        self.parser = Parser(Language(tree_sitter_ruby.language()))

    def load(self, name):
        file = (self.root / name).resolve()
        if not file.is_relative_to(self.root) or not file.is_file():
            return {}
        tree = self.parser.parse(file.read_bytes())
        sites = {}
        for n in walk(tree.root_node):
            if n.type not in (
                "assignment",
                "operator_assignment",
                "if",
                "unless",
                "if_modifier",
                "unless_modifier",
                "call",
                "return",
                "binary",
                "identifier",
                "instance_variable",
            ):
                continue
            row = n.start_point.row + 1
            if row in sites:
                continue
            branch = child(n, "condition")
            lhs = (
                child(n, "left")
                if n.type in ("assignment", "operator_assignment")
                else None
            )
            dest = (
                text(lhs)
                if lhs and lhs.type in ("identifier", "instance_variable")
                else None
            )
            part = branch or child(n, "right") if dest else branch or n
            uses = {
                text(s)
                for s in walk(part or n)
                if s.type in ("identifier", "instance_variable")
                and (not s.parent or child(s.parent, "method") != s)
            }
            sites[row] = (dest, uses, bool(branch))
        return sites

    def get(self, event):
        name = event["file"]
        if name not in self.cache:
            self.cache[name] = self.load(name)
        return self.cache[name].get(event["line"], (None, set(), False))


@dataclass
class Frame:
    name: str = ""
    bindings: dict = field(default_factory=dict)
    reads: dict = field(default_factory=dict)
    origins: dict = field(default_factory=dict)
    returned: list = field(default_factory=list)
    site: int = 0
    dest: str | None = None
    receiver: int | None = None


def redis_key(command, key):
    return hashlib.sha256((command + "\0" + key).encode()).hexdigest()


def varname(key):
    return key.partition("@")[0] if not key.startswith("@") else key


class Execution:
    def __init__(self, ruby=None):
        self.ruby = ruby
        self.nodes = []
        self.edges = []
        self.frames = [Frame()]
        self.instances = {}
        self.objects = {}
        self.finders = []
        self.searches = {}
        self.relations = []
        self.rows = {}
        self.writes = []
        self.renderers = []
        self.unknown = Counter()
        self.add("entry", "GET")

    def add(self, kind, code, event=None):
        n = {"kind": kind, "text": code}
        if event and "file" in event:
            n["loc"] = event["file"] + ":" + str(event["line"])
        i = len(self.nodes)
        self.nodes.append(n)
        if i:
            self.link(i - 1, i, "control", "next")
        return i

    def link(self, a, b, kind, label):
        if a < b:
            self.edges.append({"from": a, "to": b, "kind": kind, "label": label})

    def put(self, f, key, token, i):
        if key.startswith("@"):
            self.instances[f.receiver, key] = (i, token)
        else:
            f.bindings[key] = (i, token)

    def read(self, f, key, token, i):
        pair = (
            self.instances.get((f.receiver, key))
            if key.startswith("@")
            else f.bindings.get(key)
        )
        if pair and token and pair[1] == token:
            self.link(pair[0], i, "data", varname(key))
            f.origins[key] = pair[0]
        elif pair:
            self.unknown["unverified_read"] += 1
        if token:
            f.reads[key] = token

    def enter(self, event, parent, values):
        i = self.add("enter", event["text"], event)
        self.link(parent.site, i, "call", event["text"])
        f = Frame(
            event.get("method", event["text"]), site=i, receiver=event.get("self_id")
        )
        self.frames.append(f)
        for key, token in values.items():
            if key.startswith("@"):
                continue
            # Separate parameters. Sharing the method entry as their producer
            # would let a read of one argument depend on every other argument.
            param = self.add("parameter", varname(key), event)
            self.put(f, key, token, param)
            if not token:
                continue
            candidates = [k for k, v in parent.reads.items() if v == token]
            if len(candidates) == 1 and candidates[0] in parent.origins:
                self.link(
                    parent.origins[candidates[0]], param, "argument", varname(key)
                )
            elif candidates:
                self.unknown["ambiguous_argument"] += 1
            if token in self.objects:
                self.link(self.objects[token], param, "argument", varname(key))

    def bind(self, f, values, site):
        i = self.add("binding", ", ".join(map(varname, values)), site)
        self.link(f.site, i, "data", "assignment")
        for key, token in values.items():
            self.put(f, key, token, i)
            if not token:
                continue
            if self.ruby and isinstance(token, str) and token.startswith("n:"):
                for j, outputs in f.returned:
                    name = self.nodes[j]["text"]
                    if self.nodes[j]["kind"] == "input" and re.search(
                        r"params\[:" + re.escape(name) + r"\]\.to_i\b",
                        self.nodes[f.site]["text"],
                    ):
                        self.link(j, i, "data", "integer conversion")
            if token in self.objects:
                self.link(self.objects[token], i, "result", varname(key))
            for j, outputs in f.returned:
                if token in outputs:
                    self.link(j, i, "result", varname(key))
        f.returned.clear()

    def materialize(self, kind, i, values):
        query = values.get("query")
        if kind == "search_start":
            self.searches.pop(query, None)
            self.rows.pop(query, None)
        elif kind == "relation":
            self.relations.append((query, []))
        elif kind == "rows":
            if not self.relations:
                self.unknown["unpaired_relation"] += 1
                return
            query, statements = self.relations.pop()
            # Nested preloads may issue unrelated SQL. Require a unique
            # statement and the exact records returned by the search.
            if len(statements) == 1:
                for token in values.values():
                    self.rows.setdefault(query, {})[token] = statements[0], i
            elif values:
                self.unknown["ambiguous_relation"] += 1
        else:
            source = self.searches.get(query)
            used = set()
            for key, token in values.items():
                if key == "query" or not token.startswith("ref:"):
                    continue
                if source is None:
                    self.unknown["unpaired_search"] += 1
                    continue
                result = self.add("record", "search result")
                self.link(source, result, "result", "search membership")
                self.objects[token] = result
                pair = self.rows.get(query, {}).get(token)
                if pair:
                    sql, rows = pair
                    if pair not in used:
                        self.link(source, sql, "argument", "populate hits")
                        self.link(sql, rows, "result", "loaded relation")
                        used.add(pair)
                    self.link(rows, result, "member", "returned record")

    def external(self, e, f, values):
        kind = e["phase"]
        i = self.add(kind, e["text"])
        self.link(f.site, i, "call", kind)
        if kind in ("relation", "rows", "results", "search_start"):
            self.materialize(kind, i, values)
        elif kind == "template":
            self.renderers.append([])
        elif kind == "rendered" and self.renderers:
            for j in self.renderers.pop():
                self.link(j, i, "member", "read during rendering")
            if self.renderers:
                self.renderers[-1].append(i)
            if e.get("in_body"):
                self.writes.append(i)
        elif kind == "operation":
            self._operation(i, e, f, values)
        elif kind == "write":
            self.writes.append(i)
            self.link(f.site, i, "data", "write site")
            for origin, _ in f.returned:
                self.link(origin, i, "inferred", "nested expression")
        elif kind == "input":
            if self.ruby and e["text"] in ("controller", "action", "format"):
                self.nodes[i]["kind"] = "routing"
                return
            self.nodes[i]["inputs"] = [e["text"]]
            if values.get("value"):
                f.returned.append((i, [values["value"]]))
                if values["value"].startswith("ref:"):
                    self.objects[values["value"]] = i
        elif kind == "transform":
            source = self.objects.get(values["before"])
            if source is not None:
                self.link(source, i, "data", e["text"])
                self.objects[values["after"]] = i
        elif kind == "filter":
            self.nodes[i]["filter"] = True
            for token in set(values.values()):
                if token in self.objects:
                    self.link(self.objects[token], i, "argument", "filter value")
                for key, origin in f.origins.items():
                    if token and f.reads.get(key) == token:
                        self.link(origin, i, "argument", key)
        elif kind == "lookup":
            self.finders.append((i, []))
            for j, args in f.returned:
                if any(v and v in args for v in values.values()):
                    self.link(j, i, "argument", "lookup")
        elif kind == "loaded" and self.finders:
            _start, queries = self.finders.pop()
            for j in queries:
                self.link(j, i, "result", "finder")
            if values["record"]:
                self.objects[values["record"]] = i
        elif kind == "attribute":
            owner = self.objects.get(values["owner"])
            if owner is not None:
                self.link(owner, i, "data", e["text"])
                if self.renderers:
                    self.renderers[-1].append(i)
            if values["value"]:
                f.returned.append((i, [values["value"]]))
        elif kind in SERVICES or kind == "redis":
            self._service(i, e, f, values)

    def _operation(self, i, e, f, values):
        """Attribute client calls and their argument signatures to the owning site."""
        owner = self.nodes[f.site]
        if e["text"].startswith("redis:"):
            command = e["text"].split(":", 1)[1]
            self.nodes[i].update(text=command, effects=["redis"])
            self.link(f.site, i, "argument", "client call")
            if values.get("argument", "").startswith("s:"):
                self.nodes[i]["fingerprint"] = redis_key(command, values["argument"])
            return
        owner.setdefault("effects", []).append(e["text"])
        arguments = sorted(
            (varname(k), v)
            for k, v in {**f.reads, **values}.items()
            if v.startswith(("bytes:", "n:", "s:"))
        )
        if arguments:
            owner["fingerprint"] = hashlib.sha256(str(arguments).encode()).hexdigest()

    def _service(self, i, e, f, values):
        """Link a service result to its query, finder and observed inputs."""
        kind = e["phase"]
        if kind == "search" and values.get("$query"):
            self.searches[values["$query"]] = i
        if kind == "mysql" and self.relations:
            self.relations[-1][1].append(i)
        if kind == "redis" and values.get("key", "").startswith("s:"):
            self.nodes[i]["fingerprint"] = redis_key(e["text"], values["key"])
        if kind == "redis" and e.get("outcome"):
            self.nodes[i]["outcome"] = e["outcome"]
        if kind == "redis" and values.get("value"):
            f.returned.append((i, [values["value"]]))
        self.nodes[i]["effects"] = [kind]
        if e.get("fingerprint"):
            self.nodes[i]["fingerprint"] = e["fingerprint"]
        if kind == "mysql" and self.finders:
            start, queries = self.finders[-1]
            self.link(start, i, "argument", "finder scope")
            queries.append(i)
        for key, v in f.reads.items():
            if v and v in values.values():
                self.link(f.site, i, "argument", varname(key))

    def consume(self, e):
        phase = e["phase"]
        f = self.frames[-1]
        values = e.get("vars", {})
        if phase == "enter":
            self.enter(e, f, values)
            return
        if phase == "bind":
            self.bind(f, values, e)
            return
        if phase not in ("step", "return", "branch", "line", "leave"):
            self.external(e, f, values)
            return
        if (
            self.ruby
            and phase == "line"
            and (e.get("method") != f.name or e.get("self_id") != f.receiver)
        ):
            idx = self.add("callback", e["text"], e)
            _, names, _ = self.ruby.get(e)
            f.reads.clear()
            f.origins.clear()
            for k in names:
                if k.startswith("@") or not values.get(k):
                    continue
                owners = [
                    frame
                    for frame in self.frames
                    if frame.name == e.get("method")
                    and frame.bindings.get(k, (None, None))[1] == values[k]
                ]
                if len(owners) == 1:
                    source = owners[0].bindings[k][0]
                    self.link(source, idx, "data", k)
                    f.reads[k] = values[k]
                    f.origins[k] = source
            if not f.origins:
                self.unknown["callback_scope"] += 1
            return
        if f.dest and f.dest in values:
            self.bind(f, {f.dest: values[f.dest]}, e)
        if phase == "leave":
            if len(self.frames) == 1:
                self.unknown["orphan_return"] += 1
                return
            self.frames.pop()
            out = [values["$return"]] if self.ruby else list(f.reads.values())
            if self.nodes[f.site]["kind"] == "return":
                self.frames[-1].returned.extend(f.returned)
            self.frames[-1].returned.append((f.site, out))
            return
        f.dest = None
        uses = values.keys()
        if self.ruby:
            f.dest, uses, branch = self.ruby.get(e)
            if branch:
                phase = "branch"
        f.returned.clear()
        f.reads.clear()
        f.origins.clear()
        code = e["text"]
        i = self.add(phase, code, e)
        f.site = i
        for key in sorted(uses):
            if not self.ruby and "." in key:
                ident, attr = key.split(".", 1)
                if not re.search(
                    r"\b" + re.escape(varname(ident) + "." + attr) + r"\b", code
                ):
                    continue
            if key in values:
                self.read(f, key, values[key], i)
        if not self.ruby:
            inputs = re.findall(
                r'\.(?:PathValue|FormValue|URL\.Query\(\)\.Get)\("([^"]+)"\)', code
            )
            if ".URL.Query()" in code and not inputs:
                inputs = ["query"]
            if inputs:
                self.nodes[i]["inputs"] = inputs

    def build(self, record):
        for e in record["events"] or []:
            self.consume(e)
        final = self.add("response", "HTTP")
        self.nodes[final]["responses"] = [str(record["status"])]
        for i in self.writes:
            self.link(i, final, "result", "response write")
        if len(self.frames) != 1 or self.finders or self.renderers or self.relations:
            self.unknown["incomplete_stack"] += 1
        if record["partial"]:
            self.unknown["partial_capture"] += 1
        return {
            "entry": 0,
            "nodes": self.nodes,
            "edges": self.edges,
            "handler": record["pattern"],
            "executed": True,
            "limits": dict(self.unknown),
        }
