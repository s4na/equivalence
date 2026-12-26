"""Drain a request's jobs in a dedicated test worker, preserving causality."""

from collections import deque
from secrets import token_hex

from .bindings import statement_bindings
from .checkpoints import markers
from .sql import analyze
from .state import delta


def _descriptor(job):
    return (
        isinstance(job, dict)
        and all(isinstance(job.get(key), str) and job[key] for key in ("id", "kind"))
        and isinstance(job.get("args"), (dict, list))
    )


def drain(
    jobs, work, snapshot, initial, foreground, limit, *, bindings=None, rails=None
):
    """Run a bounded breadth-first traversal. Opaque IDs are local to a run."""
    if not isinstance(jobs, list) or len(jobs) > limit:
        raise ValueError("missing job list")
    pending = deque((None, job) for job in jobs)
    events = []
    diagnostics = {}
    seen = set()
    before = foreground
    while pending:
        if len(pending) + len(events) > limit:
            raise ValueError("job budget exceeded")
        parent, job = pending.popleft()
        if not _descriptor(job) or job["id"] in seen:
            raise ValueError("missing or repeated job identity")
        seen.add(job["id"])
        token = token_hex(16)
        reply = work({"token": token, "job": job})
        if (
            not isinstance(reply, dict)
            or reply.get("token") != token
            or reply.get("id") != job["id"]
            or reply.get("status") not in ("completed", "failed")
            or not isinstance(reply.get("jobs"), list)
            or type(reply.get("attempts", 1)) is not int
            or reply.get("attempts", 1) < 1
            or reply.get("issues", {}) != {}
        ):
            raise ValueError("missing, mismatched or incomplete job completion")
        after = snapshot()
        event = {
            "parent": parent,
            "kind": job["kind"],
            "args": job["args"],
            "status": reply["status"],
            "attempts": reply.get("attempts", 1),
            "mysql": analyze(reply.get("sql")),
            "state": delta(before, after),
            **markers(reply),
        }
        if bindings is not None and (rows := statement_bindings(reply["sql"])):
            diagnostics[str(len(events))] = rows
        if rails is not None and "rails" in reply:
            rails[str(len(events))] = reply["rails"]
        for key in ("result", "redis", "search", "timeline"):
            if key in reply:
                event[key] = reply[key]
        pending.extend((len(events), child) for child in reply["jobs"])
        events.append(event)
        before = after
    if bindings is not None:
        bindings.update(diagnostics)
    return {"foreground": delta(initial, foreground), "events": events}, before
