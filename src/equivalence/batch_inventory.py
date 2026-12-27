"""Pair candidate Rails and Go work without executing either application."""

import re
from collections import Counter, defaultdict

from .batch_calls import ACTIONS
from .batch_go import collect_go
from .batch_rails import rails_entries
from .model import require
from .rails_index import _path, classify
from .rails_work import _WorkEvidence


def _names(entry):
    if entry["kind"] == "enqueue":
        # Neither the queue label nor a synthetic source location is a job ID.
        return set()
    target = entry["target"]
    values = [target]
    owner, _, _method = target.rpartition(".")
    if owner and entry["kind"] == "worker":
        values.append(owner)
    if entry["kind"] == "registration":
        values.append(entry["registration"]["value"])
    values.extend(
        task["name"] for task in entry.get("schedules", []) if not task["conditional"]
    )
    names = set()
    for value in values:
        token = re.sub(r"[^a-z0-9]+", "_", _path(value)).strip("_")
        token = re.sub(r"_(job|worker|task|batch)$", "", token)
        token = re.sub(r"^(handle|process|run)_", "", token)
        if token and token not in {
            "job",
            "worker",
            "task",
            "batch",
            "main",
            "run",
            "perform",
            "work",
            "process",
            "handle",
        }:
            names.add(token)
    return names


def _operations(entry):
    return {
        (fact["operation"], fact.get("model") or classify(fact["table"]))
        for fact in entry["accesses"]
    }


def _calls(entry):
    # Common SQL and iteration APIs are poor standalone identifiers.
    exclude = {
        "exec_context",
        "query_context",
        "query_row_context",
        "find_by_sql",
        "select_all",
        "select_one",
        "exec_query",
        "perform_later",
        "perform_now",
        "perform_async",
        "begin_tx",
        "rows_affected",
        "last_insert_id",
    }
    exclude.update(_path(method) for methods in ACTIONS.values() for method in methods)
    names = {_path(call["method"].rstrip("!?")) for call in entry["calls"]}
    return frozenset(name for name in names - exclude if "_" in name)


def _candidates(left, right):
    # Names are useful for discovery even when a migration changed the work.
    # Require a write or multiple accesses before proposing a name-free pair.
    names = defaultdict(set)
    operations = defaultdict(set)
    calls = defaultdict(set)
    queues = defaultdict(set)
    hooks = defaultdict(set)
    for i, row in enumerate(right):
        for name in _names(row):
            names[name].add(i)
        methods = _calls(row)
        if row["kind"] == "enqueue":
            if hook := row["registration"].get("hook"):
                hooks[_path(hook)].add(i)
            key = _path(row["registration"]["value"])
            for site in row["calls"]:
                if key in {_path(site["method"]), _path(site.get("receiver", ""))}:
                    queues[key, key].add(i)
            for method in methods:
                if key in method.split("_"):
                    queues[key, method].add(i)
        if len(methods) >= 2:
            calls[methods].add(i)
        accesses = _operations(row)
        if len(accesses) > 1 or any(op != "select" for op, _ in accesses):
            operations[frozenset(accesses)].add(i)
    edges = {}
    for i, entry in enumerate(left):
        matches = defaultdict(list)
        for name in sorted(_names(entry)):
            for j in names.get(name, ()):
                matches[j].append("name:" + name)
        # A short queue name alone is weak. Corroborate a job-name token
        # with its direct action, or a shared multi-word operation on both sides.
        methods = _calls(entry)
        direct = {_path(call["method"].rstrip("!?")) for call in entry["calls"]}
        for hook in sorted(methods & _names(entry)):
            for j in hooks.get(hook, ()):
                matches[j].append("hook+call:" + hook)
        for token in sorted(set(_path(entry["target"]).replace("/", "_").split("_"))):
            targets = {
                j
                for method in methods | {token}
                if method in direct
                for j in queues.get((token, method), ())
            }
            for j in targets:
                matches[j].append("queue+call:" + token)
        for j in calls.get(methods, ()):
            matches[j].append("calls")
        for j in operations.get(frozenset(_operations(entry)), ()):
            matches[j].append("operations")
        for j in sorted(matches):
            edges[i, j] = matches[j]
        require(len(edges) <= 16384, "too many possible worker pairs")
    return edges


def inventory_batches(left, right, *, environment="production"):
    """Suggest pairs only. Source evidence cannot establish runtime equality."""
    require(
        isinstance(environment, str) and re.fullmatch(r"[A-Za-z_][\w-]*", environment),
        "expected a named Rails environment",
    )
    rails, go = _WorkEvidence(left), _WorkEvidence(right)

    def scan(ctx, entries):
        rows = sorted(
            entries, key=lambda row: (row["file"], row["line"], row["target"])
        )
        return {"entries": rows, "gaps": ctx.gaps}

    a = scan(rails, rails_entries(rails, environment))
    entries, keys = collect_go(go)
    b = scan(go, entries)
    left, right = a["entries"], b["entries"]
    matches = _candidates(left, right)
    choices = defaultdict(list)
    incoming = Counter()
    for i, j in matches:
        choices[i].append(j)
        incoming[j] += 1
    pairs, ambiguous, batches = [], [], {}
    for i, indices in choices.items():
        j = indices[0]
        duplicate = (
            right[j]["kind"] == "registration"
            and keys[right[j]["registration"]["value"]] != 1
        )
        if len(indices) != 1 or incoming[j] != 1 or duplicate:
            ambiguous.append({"left": i, "right": sorted(indices)})
            continue
        pairs.append({"left": i, "right": j, "evidence": matches[i, j]})
        if right[j]["kind"] == "registration":
            key = right[j]["registration"]["value"]
            batches[key] = {"kind": key, "args": []}
    return {
        "left": a,
        "right": b,
        "environment": environment,
        "pairs": pairs,
        "ambiguous": ambiguous,
        "left_only": [i for i in range(len(left)) if i not in choices],
        "right_only": [j for j in range(len(right)) if j not in incoming],
        "batches": batches,
    }
