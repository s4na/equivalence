"""Find Rails job declarations, scheduled commands and Rake tasks."""

from collections import defaultdict
from pathlib import Path

from .batch_calls import collect_entry
from .batch_sources import parse_sources, source_files
from .discovery import children, field, text, walk
from .rails_index import _definitions
from .rails_params import name_of
from .rails_work import _batches, _constant

_CALLBACKS = {
    f"{phase}_{event}"
    for phase in ("before", "after", "around")
    for event in ("enqueue", "perform")
}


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
            yield collect_entry(ctx, call, "rake", scope + name, block)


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
        entry = collect_entry(ctx, method, bases[base], target, field(method, "body"))
        entry["callbacks"] = [
            hook for name in reversed([*chain, base]) for hook in callbacks[name]
        ]
        entry["schedules"] = []
        yield entry


def rails_entries(ctx, environment):
    classes = defaultdict(list)
    for directory in ("app/jobs", "app/workers"):
        for path in source_files(ctx, directory, ".rb"):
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
            entry = collect_entry(
                ctx, matches[0], "command", target, field(matches[0], "body")
            )
            entry["schedules"] = []
            jobs[target] = entry
        jobs[target]["schedules"].append(schedule)
    yield from jobs.values()
    tasks = list(source_files(ctx, "lib/tasks", ".rake"))
    if (ctx.root / "Rakefile").exists():
        tasks.append(ctx.root / "Rakefile")
    for root in parse_sources(ctx, tasks, ctx.parser):
        yield from _tasks(ctx, root)
