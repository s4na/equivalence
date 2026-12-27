"""Discover Go worker registrations and resolve their local implementations."""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

import tree_sitter_go
from tree_sitter import Language, Node, Parser

from .batch_calls import collect_entry, string_literal
from .batch_sources import parse_sources, source_files
from .discovery import children, field, text, walk
from .model import require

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


@dataclass(frozen=True)
class _Registration:
    package: Path
    imports: dict[str, Path]
    call: Node
    method: str
    key: str
    handler: Node

    def resolve(self, functions):
        """Resolve the selector with the imports of this registration's file."""
        package, imports, handler = self.package, self.imports, self.handler
        name = text(handler)
        if handler.type == "func_literal":
            name = f"anonymous@{handler.start_point.row + 1}"
            return name, handler
        if handler.type == "selector_expression":
            package = imports.get(text(field(handler, "operand")))
            name = text(field(handler, "field"))
        elif self.method == "AddJob":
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
        return name, choices[0] if len(choices) == 1 else None


def collect_go(ctx):
    """Index declarations first so each handler can resolve later declarations.

    Return an entry iterator and counts including registrations whose
    implementations could not be resolved. Those keys stay ambiguous.
    """
    keys = Counter()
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
            registrations.append(
                _Registration(package, imports, call, method, key, args[1])
            )
            require(len(registrations) <= 4096, "too many worker registrations")

    return _entries(ctx, functions, registrations), keys


def _entries(ctx, functions, registrations):
    registered = set()
    scanned = 0
    for registration in registrations:
        name, node = registration.resolve(functions)
        call, method = registration.call, registration.method
        if node is None:
            ctx.gap("unresolved or ambiguous registered handler", call)
            continue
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
        entry["registration"] = dict(
            ctx.location(call), method=method, value=registration.key
        )
        if kind == "enqueue" and (hook := _assigned_hook(call)):
            entry["registration"]["hook"] = hook
        yield entry

    yield from _standalone(ctx, functions, registered)


def _standalone(ctx, functions, registered):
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
