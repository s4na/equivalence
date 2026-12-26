"""Literal Rails job definitions, enqueue sites and recurring tasks, without booting Rails."""

import json
import os
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from .discovery import children, field, text, walk
from .model import require
from .rails_graph import Evidence
from .rails_index import Index, _definitions

_CONSTANT = re.compile(r"(?:::)?[A-Z]\w*(?:::[A-Z]\w*)*", re.ASCII)
_RECURRING = "config/recurring.yml"


class _WorkEvidence(Evidence):
    """Retain unresolved fact keys even after the diagnostic budget runs out."""

    def __init__(self, root):
        super().__init__(root)
        self.unresolved = set()

    def gap(self, reason, node=None, *, enqueue=False, **scope):
        if enqueue:
            site = self.location(node)
            self.unresolved.add(("enqueues", site["file"], site["line"]))
        if "job" in scope:
            self.unresolved.add(("jobs", scope["job"]))
        if "calls" in scope:
            self.unresolved.add(("calls", scope["calls"]))
        if "batch" in scope:
            self.unresolved.add(("batches", scope["batch"]))
            self.unresolved.add(("batches",))
        super().gap(reason, node, **scope)


def _sources(ctx, prism_sources, incomplete):
    app = ctx.root / "app"
    require(app.is_dir() and not app.is_symlink(), "expected Rails application sources")
    for folder in ("jobs", "models", "controllers"):
        directory = app / folder
        if directory.is_symlink():
            incomplete.add(folder)
            ctx.gap(f"symlink skipped: app/{folder}")
            continue

        def unreadable(error, folder=folder, directory=directory):
            if isinstance(error, FileNotFoundError) and error.filename == str(
                directory
            ):
                return  # An optional source directory is absent.
            incomplete.add(folder)
            ctx.gap(f"unreadable directory in app/{folder}")

        for base, dirs, files in os.walk(directory, onerror=unreadable):
            dirs.sort()
            for entry in dirs:
                if (Path(base) / entry).is_symlink():
                    incomplete.add(folder)
                    ctx.gap(
                        "symlink skipped: "
                        + str((Path(base) / entry).relative_to(ctx.root))
                    )
            for name in sorted(files):
                if name.endswith(".rb"):
                    path = (Path(base) / name).relative_to(ctx.root)
                    collect = (
                        prism_sources if folder in ("controllers", "jobs") else None
                    )
                    try:
                        root = ctx.parse(path, collect=collect)
                    except OSError:
                        ctx.gap(f"unreadable source: {path}")
                        root = None
                    if root:
                        yield folder, root
                    else:
                        incomplete.add(folder)


def _constant(raw, site, known):
    """Resolve enclosing lexical scopes, including compact class A::B declarations."""
    if not _CONSTANT.fullmatch(raw):
        return None
    if raw.startswith("::"):
        return raw[2:]
    scopes = []
    current = site.parent
    while current:
        if current.type in ("class", "module"):
            scopes.append(text(field(current, "name")))
        current = current.parent
    owner = ""
    candidates = []
    for scope in reversed(scopes):
        owner = scope[2:] if scope.startswith("::") else owner + scope
        owner += "::"
        candidates.append(owner)
    for prefix in reversed(candidates):
        if prefix + raw.split("::")[0] in known or prefix + raw in known:
            return prefix + raw
    return raw


def _calls(ctx, method, job):
    pending = [field(method, "body")]
    while pending:
        node = pending.pop()
        if not node or node.type in ("method", "singleton_method", "class", "module"):
            continue
        if node.type == "call":
            selector = field(node, "method")
            if selector:
                yield {"method": text(selector), **ctx.location(selector)}
            else:
                ctx.gap("dynamic job call", node, calls=job)
        pending.extend(reversed(children(node)))


def _jobs(ctx, sources, names):
    bases = {"ActiveJob::Base"}
    if "ApplicationJob" not in names:
        bases.add("ApplicationJob")
    classes = {}
    for folder, root in sources:
        if folder != "jobs":
            continue
        for owner, node, _ in _definitions(root):
            if node.type == "class":
                parent = children(field(node, "superclass"))
                if owner in classes:
                    ctx.gap("reopened job class", node, job=owner)
                    classes[owner] = None
                else:
                    base = _constant(text(parent[0]), node, names) if parent else None
                    classes[owner] = (base, node)
    # Only declarations with a local inheritance path to Active Job qualify.
    while additions := {
        name
        for name, item in classes.items()
        if item and item[0] in bases and name not in bases
    }:
        bases.update(additions)
    for name, item in classes.items():
        if not item:
            continue
        _, node = item
        methods = []
        for member in children(field(node, "body")):
            if text(field(member, "method")) in (
                "private",
                "public",
                "protected",
            ) and not field(member, "receiver"):
                wrapped = children(field(member, "arguments"))
                if len(wrapped) == 1:
                    member = wrapped[0]
            if member.type == "method" and text(field(member, "name")) == "perform":
                methods.append(member)
            elif text(field(member, "method")) == "define_method":
                ctx.gap("dynamic job method", member, job=name)
        if not methods:
            continue
        if name not in bases or len(methods) != 1:
            ctx.gap("unresolved or ambiguous job declaration", node, job=name)
            continue
        method = methods[0]
        yield {
            "target": name,
            "column": method.start_point.column,
            **ctx.location(method),
            "calls": list(_calls(ctx, method, name)),
        }


def _jobs_in_bulk(call):
    """Accept direct constructors or an immediately preceding single map assignment."""
    args = children(field(call, "arguments"))
    if len(args) == 1 and args[0].type == "identifier":
        assignment = call.prev_named_sibling
        if (
            not assignment
            or assignment.type != "assignment"
            or text(field(assignment, "left")) != text(args[0])
        ):
            return []
        args = [field(assignment, "right")]
    if len(args) == 1 and args[0].type == "array":
        args = children(args[0])
    elif len(args) == 1 and text(field(args[0], "method")) in ("map", "collect"):
        args = children(field(field(args[0], "block"), "body"))
        if len(args) != 1:
            return []
    if not all(text(field(arg, "method")) == "new" for arg in args):
        return []
    return [field(arg, "receiver") for arg in args]


def _enqueues(ctx, sources, names, jobs):
    for _, root in sources:
        for call in walk(root):
            if call.type != "call":
                continue
            method = text(field(call, "method"))
            receiver = field(call, "receiver")
            if method == "perform_later":
                if text(field(receiver, "method")) == "set":
                    receiver = field(receiver, "receiver")
                receivers = [receiver]
            elif (
                method == "perform_all_later"
                and _constant(text(receiver), call, names) == "ActiveJob"
            ):
                receivers = _jobs_in_bulk(call)
            else:
                continue
            targets = [_constant(text(r), call, names) for r in receivers]
            if not targets or any(target not in jobs for target in targets):
                ctx.gap("unresolved enqueue target", call, enqueue=True)
            for target in targets:
                if target in jobs:
                    yield {"target": target, **ctx.location(call)}


# Inspect Psych nodes, never instantiate YAML objects or run ERB. Retain
# key line numbers and only resolve aliases to top-level environments.
_YAML = """
def mapping(node)
  raise unless node.is_a?(Psych::Nodes::Mapping) && !node.tag
  out = {}
  node.children.each_slice(2) do |key, value|
    raise unless key.is_a?(Psych::Nodes::Scalar) && !key.tag && !value.tag
    raise if key.value == '<<' || out.key?(key.value)
    out[key.value] = [key.start_line + 1, value]
  end
  out
end
docs = Psych.parse_stream(STDIN.read).children
raise unless docs.size == 1
envs = mapping(docs.first.root)
_, tasks = envs.fetch(ARGV.fetch(0))
if tasks.alias?
  matches = envs.values.map(&:last).select { |n| !n.alias? && n.anchor == tasks.anchor }
  raise unless matches.size == 1
  tasks = matches.first
end
puts JSON.generate(mapping(tasks).transform_values do |line, task|
  [line, mapping(task).transform_values do |at, field|
    [at, field.scalar? ? field.value : nil]
  end]
end)
"""


def _template(data):
    """Keep standalone ERB branches as conditional source, without evaluating guards."""
    lines = data.splitlines()
    guarded = set()
    depth = 0
    for i, line in enumerate(lines):
        directive = re.fullmatch(r"<%-?(.*?)-?%>", line.strip())
        if directive:
            code = directive[1].strip()
            if "%>" in code or "<%" in code:
                raise ValueError
            if code.startswith(("if ", "unless ")):
                depth += 1
            elif code == "end" and depth:
                depth -= 1
            elif not (
                code.startswith(("#", "require ", "require_relative "))
                or depth
                and code.startswith(("else", "elsif "))
            ):
                raise ValueError
            lines[i] = ""
        elif depth:
            guarded.add(i + 1)
    if depth:
        raise ValueError
    return "\n".join(lines), guarded


def _schedule(ctx, environment):
    path = ctx.root / _RECURRING
    if path.parent.is_symlink() or path.is_symlink():
        ctx.gap("symlink skipped: " + _RECURRING)
        return {}, set()
    if not path.is_file():
        return {}, set()
    try:
        with path.open("rb") as stream:
            data = stream.read(1024 * 1024 + 1)
        if len(data) > 1024 * 1024:
            raise ValueError
        source, guarded = _template(data.decode())
        with TemporaryDirectory() as cwd:
            parsed = subprocess.run(
                [
                    "ruby",
                    "--disable-gems",
                    "-rpsych",
                    "-rjson",
                    "-e",
                    _YAML,
                    "--",
                    environment,
                ],
                input=source,
                text=True,
                capture_output=True,
                check=True,
                timeout=10,
                env={"PATH": os.environ.get("PATH", os.defpath)},
                cwd=cwd,
            )
        return json.loads(parsed.stdout), guarded
    except (OSError, ValueError, subprocess.SubprocessError):
        ctx.gap("unsupported recurring configuration or missing Ruby with Psych")
        return {}, set()


def _target(ctx, kind, raw):
    if kind == "class":
        return raw.removeprefix("::") if _CONSTANT.fullmatch(raw) else None
    root = ctx.parser.parse(raw.encode()).root_node
    statements = children(root)
    if root.has_error or len(statements) != 1:
        return None
    call = statements[0]
    owner = text(field(call, "receiver"))
    method = text(field(call, "method"))
    if (
        call.type != "call"
        or not _CONSTANT.fullmatch(owner)
        or method in ("send", "public_send", "__send__")
        or not re.fullmatch(r"[a-z_]\w*[!?]?", method)
    ):
        return None
    return owner.removeprefix("::") + "." + method


def _batches(ctx, environment, jobs):
    index = Index(ctx)
    tasks, guarded = _schedule(ctx, environment)
    for name, (start, task) in tasks.items():
        kinds = task.keys() & {"class", "command"}
        schedule = task.get("schedule", (None, None))[1]
        if len(kinds) != 1 or not schedule or "<%" in name + schedule:
            ctx.gap(f"unresolved recurring task at line {start}", batch=name)
            continue
        kind = kinds.pop()
        line, raw = task[kind]
        target = _target(ctx, kind, raw) if raw and "<%" not in raw else None
        if not target:
            ctx.gap(f"unresolved recurring target at line {line}", batch=name)
            continue
        row = {
            "name": name,
            "kind": kind,
            "target": target,
            "file": _RECURRING,
            "line": line,
            "conditional": bool(
                guarded.intersection([start, *(v[0] for v in task.values())])
            ),
        }
        if kind == "class":
            if target in jobs:
                row["definition"] = {k: jobs[target][k] for k in ("file", "line")}
        else:
            owner, method = target.split(".")
            model = index.model(owner)
            member = model and model.class_methods.get(method)
            if member and member[0] == "method":
                row["definition"] = ctx.location(member[1])
        if "definition" not in row:
            ctx.gap(f"unresolved recurring definition at line {line}")
        yield row


def rails_work(root, environment="production", *, prism_sources=None):
    """Return static sites only. A recorded call need not run for any given input."""
    require(
        isinstance(environment, str) and re.fullmatch(r"[A-Za-z_][\w-]*", environment),
        "expected a named Rails environment",
    )
    ctx = _WorkEvidence(root)
    # Completeness must not depend on the size cap for diagnostic messages.
    incomplete = set()
    sources = list(_sources(ctx, prism_sources, incomplete))
    names = {owner for _, source in sources for owner, _, _ in _definitions(source)}
    jobs = {job["target"]: job for job in _jobs(ctx, sources, names)}
    enqueues = list(_enqueues(ctx, sources, names, jobs))
    batches = list(_batches(ctx, environment, jobs))
    return {
        "environment": environment,
        "files": sorted(ctx.files.values()),
        "incomplete_folders": sorted(incomplete),
        "jobs": list(jobs.values()),
        "enqueues": enqueues,
        "batches": batches,
        "unresolved": sorted(ctx.unresolved),
        "gaps": ctx.gaps,
    }
