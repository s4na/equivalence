"""Find candidate Rails and Go work without executing either application."""

import re
from collections import Counter, defaultdict
from pathlib import Path

import tree_sitter_go
from tree_sitter import Language, Parser

from .batch_calls import ACTIONS, collect_entry, string_literal
from .batch_rails import rails_entries
from .batch_sources import parse_sources, source_files
from .discovery import children, field, text, walk
from .model import require
from .rails_index import _path, classify
from .rails_work import _WorkEvidence

_HANDLERS = {"Handle", "HandleFunc", "RegisterJob", "RegisterTask", "RegisterWorker"}


def _imports(root, module):
    """Map ordinary package selectors to in-tree paths without running the Go toolchain."""
    result = {}
    for node in children(root):
        if not module or node.type != "import_declaration":
            continue
        for spec in walk(node):
            if spec.type != "import_spec":
                continue
            path = string_literal(field(spec, "path"))
            if not path or not path.startswith(module + "/"):
                continue
            name = text(field(spec, "name")) or path.rsplit("/", 1)[-1]
            if name not in (".", "_"):
                result[name] = Path(path[len(module) + 1 :])
    return result


def _http_pattern(node):
    # Exclude ServeMux patterns even when a path or suffix is dynamic.
    while node.type == "binary_expression" and text(field(node, "operator")) == "+":
        node = field(node, "left")
    prefix = string_literal(node) or ""
    return "/" in prefix or re.match(
        r"(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS|CONNECT|TRACE) ", prefix
    )


def _assigned_hook(call):
    """A field assigned a function whose only statement enqueues this closure."""
    node = call
    for expected in ("expression_statement", "statement_list", "block", "func_literal"):
        node = node.parent
        if not node or node.type != expected:
            return None
        if expected == "statement_list" and len(children(node)) != 1:
            return None
    values = node.parent
    if not values or values.type != "expression_list" or children(values) != [node]:
        return None
    assignment = values.parent
    if not assignment or assignment.type != "assignment_statement":
        return None
    targets = children(field(assignment, "left"))
    if len(targets) == 1 and targets[0].type == "selector_expression":
        return text(field(targets[0], "field"))
    return None


def _go(ctx, keys):
    module = None
    mod = ctx.root / "go.mod"
    if mod.is_file() and not mod.is_symlink():
        with mod.open("rb") as stream:
            match = re.search(rb"(?m)^module\s+([a-zA-Z0-9_./-]+)", stream.read(65536))
            if match:
                module = match[1].decode()
    functions = defaultdict(list)
    registrations = []
    for root in parse_sources(
        ctx, source_files(ctx, ".", ".go"), Parser(Language(tree_sitter_go.language()))
    ):
        package = Path(ctx.files[root.id]).parent
        imports = _imports(root, module)
        for node in children(root):
            if node.type not in {"function_declaration", "method_declaration"}:
                continue
            name = text(field(node, "name"))
            receiver = children(field(node, "receiver"))
            if receiver:
                owner = text(field(receiver[0], "type")).lstrip("*")
                name = owner + "." + name
            functions[package, name].append(node)
        for call in walk(root):
            if call.type != "call_expression":
                continue
            fn = field(call, "function")
            method = text(field(fn, "field") or fn)
            if method not in _HANDLERS | {"AddFunc", "AddJob", "Enqueue"}:
                continue
            args = children(field(call, "arguments"))
            if len(args) != 2 and method not in _HANDLERS:
                continue
            if method == "Enqueue" and args[1].type != "func_literal":
                continue  # Payload-only enqueues supply no implementation.
            if not args:
                ctx.gap("missing worker registration arguments", call)
                continue
            if method in {"Handle", "HandleFunc"} and _http_pattern(args[0]):
                continue
            key = string_literal(args[0])
            if not key or not key.strip() or len(key) > 512:
                ctx.gap("dynamic worker registration", call)
                continue
            if method in _HANDLERS:
                keys[key] += 1
                if len(args) != 2:
                    # Unsupported overloads still make this key ambiguous.
                    ctx.gap("unsupported worker registration arguments", call)
                    continue
            registrations.append((package, imports, call, method, key, args[1]))
            require(len(registrations) <= 4096, "too many worker registrations")

    registered = set()
    scanned = 0
    for package, imports, call, method, key, handler in registrations:
        name = text(handler)
        if handler.type == "func_literal":
            name = f"anonymous@{handler.start_point.row + 1}"
            node = handler
        else:
            if handler.type == "selector_expression":
                package = imports.get(text(field(handler, "operand")))
                name = text(field(handler, "field"))
            elif method == "AddJob":
                value = (
                    field(handler, "operand")
                    if text(field(handler, "operator")) == "&"
                    else handler
                )
                typ = (
                    field(value, "type")
                    if value and value.type == "composite_literal"
                    else None
                )
                if typ and typ.type == "qualified_type":
                    package = imports.get(text(field(typ, "package")))
                    typ = field(typ, "name")
                name = text(typ) + ".Run"
            elif handler.type != "identifier":
                package = None
            choices = functions.get((package, name), [])
            if len(choices) != 1:
                ctx.gap("unresolved or ambiguous registered handler", call)
                continue
            node = choices[0]
        # A single handler can be registered under many names. Keep work
        # proportional to the budget even if all declarations reuse it.
        scanned += node.end_byte - node.start_byte
        require(scanned <= 64 * 1024 * 1024, "registered handler budget exceeded")
        registered.add(node.id)
        kind = "registration"
        if method in {"AddFunc", "AddJob"}:
            kind = "cron"
        elif method == "Enqueue":
            kind = "enqueue"
        entry = collect_entry(ctx, node, kind, name, field(node, "body"))
        entry["registration"] = dict(ctx.location(call), method=method, value=key)
        if kind == "enqueue" and (hook := _assigned_hook(call)):
            entry["registration"]["hook"] = hook
        yield entry

    for (_, name), nodes in functions.items():
        for node in nodes:
            if node.id in registered:
                continue
            owner, _, method = name.rpartition(".")
            parameters = text(field(node, "parameters"))
            if name == "main":
                directory = Path(ctx.location(node)["file"]).parent
                if "cmd" in directory.parts and re.search(
                    r"(^|[-_])(worker|job|batch|task)s?$", directory.name
                ):
                    yield collect_entry(
                        ctx, node, "command", directory.name, field(node, "body")
                    )
                continue
            if (
                (
                    owner.endswith(("Job", "Worker", "Task"))
                    and method
                    in {"Run", "Perform", "Work", "Process", "Handle", "ProcessTask"}
                )
                or (
                    not owner
                    and re.search(r"(?:Job|Worker|Task|Batch)$", method)
                    and not re.match(r"^(?:New|Register|Enqueue)", method)
                )
                or re.search(r"\basynq\.Task\b", parameters)
            ):
                yield collect_entry(ctx, node, "worker", name, field(node, "body"))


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
    keys = Counter()

    def scan(ctx, entries):
        rows = sorted(
            entries, key=lambda row: (row["file"], row["line"], row["target"])
        )
        return {"entries": rows, "gaps": ctx.gaps}

    a, b = scan(rails, rails_entries(rails, environment)), scan(go, _go(go, keys))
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
