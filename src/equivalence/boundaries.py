"""Project source candidates and observed calls onto the same external operations."""

from collections import defaultdict
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp

from . import batches, contracts, sql
from .model import Unsupported, require
from .observation_json import observation_key
from .rails_index import _path
from .rails_routes import _plural
from .rails_views import pointer


@dataclass(frozen=True, order=True)
class Operation:
    layer: str
    action: str
    target: str

    def describe(self):
        return {"layer": self.layer, "action": self.action, "target": self.target}


@dataclass
class Candidates:
    sites: dict = field(default_factory=lambda: defaultdict(list))
    gaps: list = field(default_factory=list)
    overlaps: list[str] = field(default_factory=list)

    def add(self, operation, location, **metadata):
        self.sites[operation].append({"location": location, **metadata})


def statement_operations(statement):
    """Do not count aliases, CTE names or the target of a write as reads."""
    try:
        # Use the recorder's parser for MySQL modifiers and executable comments.
        # Placeholder values play no part in identifying physical tables.
        slots = sum(
            token.token_type == sql.TokenType.PLACEHOLDER
            for token in sqlglot.tokenize(statement, read="mysql")
        )
        tree = sql._bound({"sql": statement, "args": [0] * slots})
        require(
            isinstance(tree, (exp.Select, exp.Insert, exp.Update, exp.Delete))
            and not tree.find(exp.With),
            "unresolved SQL operation",
        )
        operations = []
        if not isinstance(tree, exp.Select):
            table = sql._target(tree)
            if (
                table.args.get("joins")
                or tree.args.get("using")
                or tree.args.get("tables")
            ):
                raise ValueError
            operations.append(Operation("mysql", tree.key, sql._table_name(table)))
        for query in tree.find_all(exp.Select):
            for source in sql._sources(query):
                if isinstance(source, exp.Subquery):
                    continue
                name = sql._table_name(source)
                operations.append(Operation("mysql", "read", name))
                if query.args.get("locks"):
                    operations.append(Operation("mysql", "lock", name))
        return operations
    except (
        sqlglot.errors.SqlglotError,
        RecursionError,
        ValueError,
        AttributeError,
    ) as exc:
        raise Unsupported("unresolved SQL operation") from exc


def rails_candidates(trace, tables):
    """A relation is a candidate read. It may remain lazy or feed a write."""
    result = Candidates(gaps=list(trace["gaps"]))
    nodes = trace["nodes"]
    for query in trace["queries"]:
        model, method = query["model"], query["operation"]
        node = nodes[query["node"]]
        target = tables.get(model) or _plural(_path(model.split("::")[-1]))
        site = f"{node.get('file')}:{node.get('line')}"
        meta = {
            "method": method,
            "inputs": sorted(set(query["inputs"] + query["receiver_inputs"])),
        }
        if query["kind"] == "search":
            if query.get("index"):
                result.add(Operation("search", "search", query["index"]), site, **meta)
            else:
                result.gaps.append("dynamic search target")
            continue
        meta.update(
            model=model, table_source="explicit" if model in tables else "convention"
        )
        if query["kind"] != "write":
            kinds = ["read"]
            if method == "lock":
                kinds.append("lock")
        elif method.startswith(("create", "insert")):
            kinds = ["insert"]
        elif method.startswith(("delete", "destroy")):
            kinds = ["delete"]
        elif method.startswith("update"):
            kinds = ["update"]
        elif method.startswith("find_or_create"):
            kinds = ["read", "insert"]
        else:
            kinds = ["insert", "update"]
            result.gaps.append("unresolved write kind at " + site)
        for action in kinds:
            result.add(Operation("mysql", action, target), site, **meta)

    for output in trace["outputs"]:
        node = nodes[output["node"]]
        result.add(
            Operation("http", "field", output["field"]),
            f"{node.get('file')}:{node.get('line')}",
            inputs=output["inputs"],
            guards=output["guard_inputs"],
            via_query=sorted(output["paths"]),
        )
    return result


def _fields(value, prefix="", depth=0):
    require(depth <= 64, "excessive response nesting")
    if isinstance(value, dict):
        for key, item in value.items():
            require(key != "*", "ambiguous literal wildcard")
            yield from _fields(item, pointer(prefix, key), depth + 1)
    elif isinstance(value, list):
        for item in value:
            yield from _fields(item, prefix + "/*", depth + 1)
    else:
        yield Operation("http", "field", prefix)


def _database(record):
    """Check the recorder's independent sequence before consuming SQL."""
    statements = record["mysql"].get("statements")
    require(
        isinstance(statements, list)
        and all(isinstance(item, str) and item for item in statements)
        and isinstance(record.get("order"), dict),
        "invalid SQL recording",
    )
    try:
        plan = sql.analyze([{"sql": s, "args": []} for s in statements])
    except ValueError as exc:
        raise Unsupported("unsupported SQL recording") from exc
    require(
        observation_key(plan["effects"])
        == observation_key(record["order"].get("events")),
        "inconsistent SQL order",
    )
    operations = []
    for index, statement in enumerate(statements):
        if statement in ("BEGIN", "COMMIT", "ROLLBACK", "START TRANSACTION"):
            continue
        for op in statement_operations(statement):
            operations.append((index, op))
    return operations


def _service(layer, call):
    require(isinstance(call, dict), "invalid service event")
    if layer == "redis":
        command = call.get("command")
        require(isinstance(command, str) and command.strip(), "missing Redis command")
        return Operation(layer, "command", command.upper())
    path = call.get("path")
    require(isinstance(path, str) and path.startswith("/"), "missing search path")
    parts = path.partition("?")[0].split("/")
    require(len(parts) >= 3 and parts[1] and parts[2], "missing search index")
    method = call.get("method")
    require(method in ("GET", "POST", "PUT", "DELETE"), "missing search method")
    action = "search" if parts[2] == "_search" else method + " " + parts[2]
    return Operation(layer, action, parts[1])


def observed(record, layers):
    """Project only complete layers. Keep independent paths into the recording."""
    sites = defaultdict(list)
    available = set()
    gaps = []
    for layer in ("mysql", "redis", "search", "http"):
        if layer not in layers or layers[layer].get("reasons"):
            continue
        try:
            require(isinstance(record.get(layer), dict), "invalid layer")
            if layer == "http":
                require("body" in record[layer], "missing response")
                body = record[layer]["body"]
                events = (
                    []
                    if body is None
                    else [(None, op) for op in sorted(set(_fields(body)))]
                )
            elif layer == "mysql":
                require(
                    "order" in layers
                    and not layers["order"].get("reasons")
                    and record.get("projection") != "adapter",
                    "raw SQL and order required",
                )
                events = _database(record)
            else:
                calls = record[layer].get("calls")
                require(isinstance(calls, list), "raw service calls required")
                events = [(i, _service(layer, c)) for i, c in enumerate(calls)]
            available.add(layer)
            for index, op in events:
                sites[op].append(index)
        except Unsupported as exc:
            gaps.append(f"{layer}: {exc}")
    if (
        "state" in layers
        and not layers["state"].get("reasons")
        and not contracts.valid_state(record.get("state"))
    ):
        gaps.append("invalid state delta")
    return sites, available, gaps


def validate_calls(record):
    # Repeatedly recording broken probes is still incomplete evidence.
    layers = {k: {} for k in ("mysql", "order", "redis", "search") if k in record}
    _, _, gaps = observed(record, layers)
    require(not gaps, "; ".join(gaps))


def _validate_event(event):
    """Check a raw worker event after the shared flow shape checks."""
    # A raw event cannot carry a second order stream or an unresolved probe.
    require(
        event["kind"].strip()
        and event.get("issues", {}) == {}
        and event.keys()
        <= {
            "parent",
            "kind",
            "args",
            "status",
            "attempts",
            "state",
            "mysql",
            "enqueues",
            "result",
            "redis",
            "search",
            "timeline",
            "issues",
        }
        and event["mysql"].keys() == {"statements", "effects"},
        "incomplete or inconsistent job event",
    )
    validate_calls({**event, "order": {"events": event["mysql"]["effects"]}})


def validate_jobs(jobs):
    require(
        jobs.keys() <= {"foreground", "events", "enqueues", "issues"}
        and jobs.get("issues", {}) == {},
        "incomplete job observations",
    )
    previous = -1
    for event in jobs["events"]:
        parent = -1 if event["parent"] is None else event["parent"]
        require(parent >= previous, "inconsistent worker order")
        previous = parent
        _validate_event(event)


def _jobs_complete(record):
    jobs = record["jobs"]
    effects = [{"state": jobs["foreground"]}, *jobs["events"]]
    if not all(contracts.valid_state(event["state"]) for event in effects):
        return False
    try:
        validate_jobs(jobs)
        return observation_key(batches._net_state(effects)) == observation_key(
            record.get("state")
        )
    except (ValueError, Unsupported):
        return False


def validate(record, layers):
    """Withhold contradictory evidence without hiding independent differences."""
    sites, available, gaps = observed(record, layers)
    issues = dict(record.get("issues", {}))
    for layer in ("mysql", "redis", "search"):
        if layer not in layers or layer in available:
            continue
        issues.setdefault(layer, "unverified calls")
        if layer == "mysql":
            issues.setdefault("order", "unverified SQL sequence")
        if "timeline" in record:
            issues.setdefault("timeline", "unverified calls")
    if "state" in layers and not contracts.valid_state(record.get("state")):
        issues.setdefault("state", "invalid state delta")
    if (
        "jobs" in layers
        and not layers["jobs"].get("reasons")
        and not _jobs_complete(record)
    ):
        issues["jobs"] = "inconsistent job evidence"
        issues["state"] = "inconsistent job effects"
    return {**record, "issues": issues}, (sites, available, gaps)


def coverage(source, projection):
    sites, available, gaps = projection
    evidence = defaultdict(list)
    for op in sorted(sites.keys() | source.sites.keys()):
        if op.layer not in available:
            kind = "unmeasured"
        elif op not in sites:
            kind = "source_only"
        elif op not in source.sites:
            kind = "runtime_only"
        else:
            kind = "both"
        row = op.describe()
        if op in sites and op.layer != "http":
            row["calls"] = sites[op]
        if op in source.sites:
            row["sites"] = source.sites[op]
        evidence[kind].append(row)
    return {"coverage": dict(evidence), "gaps": gaps}
