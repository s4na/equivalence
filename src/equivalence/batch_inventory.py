"""Find candidate Rails and Go work without executing either application."""

import os
import re
from collections import Counter, defaultdict
from pathlib import Path

import sqlglot
import tree_sitter_go
from sqlglot import exp
from sqlglot.errors import SqlglotError
from tree_sitter import Language, Parser

from .discovery import children, field, literal, text, walk
from .inventory import _SKIP
from .model import Unsupported, require
from .rails_index import _definitions, _path, classify
from .rails_params import name_of
from .rails_work import _batches, _constant, _WorkEvidence

_LOOPS = {"find_each", "find_in_batches", "in_batches"}
_ACTIONS = {
    "select": _LOOPS
    | {"find", "find_by", "first", "last", "pluck", "count", "exists?"},
    "update": {"update", "update_all", "touch_all"},
    "insert": {"create", "insert", "insert_all"},
    "delete": {"delete", "destroy", "delete_all", "destroy_all"},
}
_CALLBACKS = {
    f"{phase}_{event}"
    for phase in ("before", "after", "around")
    for event in ("enqueue", "perform")
}
_HANDLERS = {"Handle", "HandleFunc", "RegisterJob", "RegisterTask", "RegisterWorker"}


def _string(node):
    if node and node.type == "raw_string_literal":
        return text(node)[1:-1]
    try:
        return literal(node)
    except Unsupported:
        return None


def _sql(value):
    """Only direct single-table statements give usable operation evidence."""
    if not value or len(value) > 16384:
        return None
    try:
        statements = sqlglot.parse(value, read="mysql")
    except (SqlglotError, RecursionError):
        return None
    if len(statements) != 1 or not isinstance(
        statements[0], (exp.Select, exp.Insert, exp.Update, exp.Delete)
    ):
        return None
    query = statements[0]
    tables = list(query.find_all(exp.Table))
    if (
        len(tables) == 1
        and isinstance(tables[0].this, exp.Identifier)
        and len(tables[0].parts) == 1
    ):
        return {"operation": query.key, "table": tables[0].name}
    return None


def _option(node, *, scalar=False):
    if (
        node
        and node.type == "integer"
        and re.fullmatch(r"0|[1-9](?:_?[0-9]){0,17}", text(node))
    ):
        return int(text(node))
    if node and node.type in {"true", "false"}:
        return node.type == "true"
    if not scalar and node and node.type in {"array", "symbol_array"}:
        return [_option(n, scalar=True) for n in children(node)]
    return name_of(node)


def _loop(ctx, call, method):
    values = {}
    for arg in children(field(call, "arguments")):
        key = name_of(field(arg, "key"))
        if key and key not in values:
            value = _option(field(arg, "value"))
            values[key] = value
            if value is not None and not (isinstance(value, list) and None in value):
                continue
        elif key:
            values[key] = None
        ctx.gap("dynamic or duplicate batch option", arg)
    return {
        "line": field(call, "method").start_point.row + 1,
        "method": method,
        "options": values,
    }


def _receiver_model(call):
    receiver = field(call, "receiver")
    # Scope chains and ordinary batch blocks retain the base model.
    for _ in range(32):
        if not receiver:
            return None
        if receiver.type in ("constant", "scope_resolution"):
            return text(receiver).removeprefix("::")
        if receiver.type != "call" or text(field(receiver, "method")) not in (
            _LOOPS
            | {
                "where",
                "all",
                "order",
                "limit",
                "select",
                "find",
                "find_by",
                "first",
                "last",
                "unscoped",
                "joins",
                "includes",
            }
        ):
            return None
        receiver = field(receiver, "receiver")
    return None


def _block_model(call):
    variable = field(call, "receiver")
    if not variable or variable.type != "identifier":
        return None
    scope = call.parent
    while scope and scope.type not in {
        "method",
        "singleton_method",
        "block",
        "do_block",
    }:
        scope = scope.parent
    if not scope or scope.type not in {"block", "do_block"}:
        return None
    params = children(field(scope, "parameters"))
    outer = scope.parent
    if (
        len(params) != 1
        or text(params[0]) != text(variable)
        or text(field(outer, "method")) not in {"find_each", "in_batches"}
    ):
        return None
    if any(
        n.type in {"assignment", "operator_assignment"}
        and text(field(n, "left")) == text(variable)
        for n in walk(scope)
    ):
        return None
    return _receiver_model(outer)


def _sites(body):
    """Keep lexical selector order even in chains with nested Ruby blocks."""
    sites = []
    pending = [body] if body is not None else []
    while pending:
        call = pending.pop()
        if call.type in {
            "method",
            "singleton_method",
            "class",
            "module",
            "func_literal",
            "lambda",
        }:
            continue
        pending.extend(children(call))
        if call.type not in {"call", "call_expression"}:
            continue
        selector = field(call, "method") or field(call, "function")
        if selector:
            sites.append((field(selector, "field") or selector, call))
    return sorted(sites, key=lambda site: site[0].start_byte)


def _entry(ctx, node, kind, target, body):
    """Collect direct call sites. Nested handler declarations belong to separate entries."""
    entry = dict(
        ctx.location(node), kind=kind, target=target, calls=[], accesses=[], loops=[]
    )
    for selector, call in _sites(body):
        name = text(selector)
        args = children(field(call, "arguments"))
        if call.type == "call":
            if name in _LOOPS:
                entry["loops"].append(_loop(ctx, call, name))
            operation = next(
                (k for k, v in _ACTIONS.items() if name.rstrip("!") in v), None
            )
            if operation and (model := _receiver_model(call) or _block_model(call)):
                entry["accesses"].append({"operation": operation, "model": model})
            direct = name in {
                "execute",
                "exec_query",
                "select_all",
                "select_one",
                "find_by_sql",
            }
            offset = 0
        else:
            direct = name.removesuffix("Context") in {
                "Exec",
                "Query",
                "QueryRow",
            }
            offset = int(name.endswith("Context"))
        if direct and len(args) > offset:
            access = _sql(_string(args[offset]))
            if access:
                entry["accesses"].append(access)
            else:
                ctx.gap("dynamic or unsupported SQL", call)
        if name and re.fullmatch(r"[\w!?]+", name):
            site = {"method": name, "line": selector.start_point.row + 1}
            if kind == "enqueue":
                receiver = field(field(call, "function"), "operand")
                member = field(receiver, "field")
                if member:
                    site["receiver"] = text(member)
            entry["calls"].append(site)
    return entry


def _tasks(ctx, body, scope="", depth=0):
    if depth >= 16:
        ctx.gap("Rake namespace limit", body)
        return
    for call in children(body):
        method = text(field(call, "method"))
        if field(call, "receiver") or method not in {"task", "namespace"}:
            continue
        args = children(field(call, "arguments"))
        key = args[0] if args else None
        if key and key.type == "pair":
            key = field(key, "key")
        name = name_of(key)
        block = field(call, "block")
        if not name or not block:
            ctx.gap("dynamic Rake declaration or missing body", call)
        elif method == "namespace":
            yield from _tasks(ctx, field(block, "body"), scope + name + ":", depth + 1)
        else:
            yield _entry(ctx, call, "rake", scope + name, block)


def _jobs(ctx, classes):
    bases = {"ActiveJob::Base": "active_job"}
    if "ApplicationJob" not in classes:
        bases["ApplicationJob"] = "active_job"
    parents, handlers, callbacks = {}, {}, defaultdict(list)
    for target, nodes in classes.items():
        if len(nodes) != 1:
            ctx.gap("reopened worker class", nodes[0])
            continue
        node = nodes[0]
        parent = children(field(node, "superclass"))
        if parent:
            parents[target] = _constant(text(parent[0]), node, classes)
        methods = []
        for member in children(field(node, "body")):
            if member.type == "method" and text(field(member, "name")) == "perform":
                methods.append(member)
            if member.type != "call" or field(member, "receiver"):
                continue
            name = text(field(member, "method"))
            args = children(field(member, "arguments"))
            if name == "include" and any(
                text(arg).removeprefix("::") in {"Sidekiq::Worker", "Sidekiq::Job"}
                for arg in args
            ):
                bases[target] = "sidekiq"
            if name in _CALLBACKS:
                methods_or_blocks = [arg for arg in args if arg.type != "pair"]
                for arg in methods_or_blocks or [None]:
                    callbacks[target].append(
                        dict(ctx.location(member), hook=name, method=name_of(arg))
                    )
        if len(methods) == 1:
            handlers[target] = methods[0]
        elif methods:
            ctx.gap("ambiguous perform declaration", node)
    for target, method in handlers.items():
        chain = []
        base = target
        while base and base not in bases and base not in chain and len(chain) < 32:
            chain.append(base)
            base = parents.get(base)
        if base not in bases:
            ctx.gap("unresolved worker superclass", method)
            continue
        entry = _entry(ctx, method, bases[base], target, field(method, "body"))
        entry["callbacks"] = [
            hook for name in reversed([*chain, base]) for hook in callbacks[name]
        ]
        entry["schedules"] = []
        yield entry


def _extra_sources(ctx, paths, parser):
    # Keep the trees alive as long as their node IDs key the source map.
    for path in paths:
        relative = path.relative_to(ctx.root)
        if path.is_symlink() or not path.is_file():
            ctx.gap(f"non-regular file skipped: {relative}")
            continue
        with path.open("rb") as stream:
            data = stream.read(4 * 1024 * 1024 + 1)
        ctx.bytes_read += len(data)
        require(
            len(ctx.trees) < 4096 and ctx.bytes_read <= 64 * 1024 * 1024,
            "batch source budget exceeded",
        )
        if len(data) > 4 * 1024 * 1024:
            ctx.gap(f"oversized source: {relative}")
            continue
        try:
            data.decode("utf8")
        except UnicodeDecodeError:
            ctx.gap(f"unsupported encoding: {relative}")
            continue
        tree = parser.parse(data)
        if tree.root_node.has_error:
            ctx.gap(f"source syntax error: {relative}")
            continue
        ctx.files[tree.root_node.id] = str(relative)
        ctx.trees[relative] = tree
        yield tree.root_node


def _files(ctx, folder, suffix):
    top = ctx.root / folder
    if top.parent.is_symlink() or top.is_symlink():
        ctx.gap(f"symlink skipped: {folder}")
        return
    if not top.is_dir():
        return

    def unreadable(_):
        ctx.gap(f"unreadable directory in {folder}")

    for base, dirs, files in os.walk(top, onerror=unreadable):
        if suffix == ".go":
            dirs[:] = [
                name for name in dirs if name not in _SKIP and not name.startswith(".")
            ]
            files = [
                name
                for name in files
                if not name.startswith(".") and not name.endswith("_test.go")
            ]
        dirs.sort()
        for name in dirs:
            if (Path(base) / name).is_symlink():
                ctx.gap(
                    "symlink skipped: " + str((Path(base) / name).relative_to(ctx.root))
                )
        for name in sorted(files):
            if name.endswith(suffix):
                yield Path(base) / name


def _rails(ctx, environment):
    classes = defaultdict(list)
    for directory in ("app/jobs", "app/workers"):
        for path in _files(ctx, directory, ".rb"):
            root = ctx.parse(path.relative_to(ctx.root))
            for target, node, _ in _definitions(root):
                if node.type == "class":
                    classes[target].append(node)
    jobs = {job["target"]: job for job in _jobs(ctx, classes)}
    for schedule in _batches(ctx, environment, jobs):
        target = schedule["target"]
        if "definition" not in schedule:
            continue
        if schedule["kind"] == "command" and target not in jobs:
            location = schedule["definition"]
            body = ctx.trees[Path(location["file"])].root_node
            matches = [
                n
                for n in walk(body)
                if n.type in {"method", "singleton_method"}
                and n.start_point.row + 1 == location["line"]
            ]
            if len(matches) != 1:
                ctx.gap("ambiguous scheduled command")
                continue
            entry = _entry(
                ctx, matches[0], "command", target, field(matches[0], "body")
            )
            entry["schedules"] = []
            jobs[target] = entry
        jobs[target]["schedules"].append(schedule)
    yield from jobs.values()
    tasks = list(_files(ctx, "lib/tasks", ".rake"))
    if (ctx.root / "Rakefile").exists():
        tasks.append(ctx.root / "Rakefile")
    for root in _extra_sources(ctx, tasks, ctx.parser):
        yield from _tasks(ctx, root)


def _imports(root, module):
    """Map ordinary package selectors to in-tree paths without running the Go toolchain."""
    result = {}
    for node in children(root):
        if not module or node.type != "import_declaration":
            continue
        for spec in walk(node):
            if spec.type != "import_spec":
                continue
            path = _string(field(spec, "path"))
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
    prefix = _string(node) or ""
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
    for root in _extra_sources(
        ctx, _files(ctx, ".", ".go"), Parser(Language(tree_sitter_go.language()))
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
            key = _string(args[0])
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
        entry = _entry(ctx, node, kind, name, field(node, "body"))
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
                    yield _entry(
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
                yield _entry(ctx, node, "worker", name, field(node, "body"))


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
    exclude.update(_path(method) for methods in _ACTIONS.values() for method in methods)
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

    a, b = scan(rails, _rails(rails, environment)), scan(go, _go(go, keys))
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
