"""Observe one application and its worker through the same service relays."""

import os
import shlex
from copy import deepcopy
from dataclasses import dataclass
from functools import partial
from secrets import token_hex

from . import batches
from .checkpoints import markers
from .driver import driver
from .jobs import drain
from .model import require
from .samples import observe
from .services import service_capture
from .state import MySQLSnapshot, delta, fingerprint


def _invoke(app, request, capture, seen):
    """Service relays collect actual commands without application annotations."""
    capture.begin()
    try:
        raw = app(request)
    finally:
        trace = capture.end(allow_idle=True)
    require(isinstance(raw, dict), "expected a driver object")
    issues = raw.setdefault("issues", {})
    require(isinstance(issues, dict), "invalid driver issues")
    issues.update(trace.pop("issues"))
    if "timeline" in raw:
        issues["timeline"] = "timeline must come from the recorder"
        raw.pop("timeline")
    if "timeline" in trace:
        # The recorder owns the sequence. An absent marker must never look
        # like an execution that simply used fewer SQL statements.
        order = trace.pop("timeline")
        sql = raw.get("sql")
        if (
            not isinstance(sql, list)
            or len(sql) != order["events"].count("mysql")
            or issues.keys() & {"mysql", "redis", "search", "order"}
        ):
            issues["timeline"] = "incomplete cross-service order"
        raw["timeline"] = order
    for layer, log in trace.items():
        if log["calls"]:
            seen.add(layer)
        if layer in raw:
            log["driver"] = raw[layer]
        raw[layer] = log
    return raw


@dataclass
class Target:
    app: object
    snapshot: MySQLSnapshot
    capture: object
    worker: object
    max_jobs: int

    @classmethod
    def launch(
        cls,
        scope,
        app,
        reader,
        redis_port,
        search_port,
        *,
        timeline,
        worker,
        max_jobs,
        job_timeout,
        standalone,
        extra_env=None,
        observe_calls=None,
    ):
        """Keep relays, application and worker alive for the same fixture."""
        capture = scope.enter_context(
            service_capture(redis_port, search_port, timeline=timeline)
        )
        env = os.environ.copy()
        for key in (
            "EQUIV_REDIS_URL",
            "EQUIV_SEARCH_URL",
            "EQUIV_SQL_EVENTS",
            "EQUIV_HTTP_URL",
            "EQUIV_SMTP_HOST",
            "EQUIV_SMTP_PORT",
            "EQUIV_DELIVERY_TOKEN",
        ):
            env.pop(key, None)
        env.update(capture.env)
        if extra_env is not None:
            env.update(extra_env)
        run = scope.enter_context(
            driver(app, env=env, timeout=job_timeout if standalone else 90)
        )
        work = None
        if worker is not None:
            cmd = app if worker == "-" else shlex.split(worker)
            work = scope.enter_context(driver(cmd, env=env, timeout=job_timeout))
        if observe_calls is not None:
            run = partial(observe_calls, run)
            if work:
                work = partial(observe_calls, work)
        return cls(run, reader, capture, work, max_jobs)

    def batch(self, spec):
        initial = self.snapshot()
        root = {"id": token_hex(16), **deepcopy(spec)}
        seen = set()
        issues = {}
        row = {
            "batch": spec,
            "profile": batches.PROFILE,
            "initial": fingerprint(initial),
            "issues": issues,
        }

        def execute(message):
            # The root goes to the driver. Descendants may use a separate
            # worker, but all executions share the recorder's service relays.
            app = (
                self.app
                if message["job"]["id"] == root["id"]
                else self.worker or self.app
            )
            reply = _invoke(app, message, self.capture, seen)
            for layer in ("redis", "search"):
                if layer in reply and layer not in self.capture.layers:
                    raise ValueError("batch service calls require a recorder relay")
            return reply

        try:
            bindings, rails = {}, {}
            jobs, after = drain(
                [root],
                execute,
                self.snapshot,
                initial,
                initial,
                self.max_jobs,
                bindings=bindings,
                rails=rails,
            )
            row.update(batches.summaries(jobs["events"]))
            row.update(jobs=jobs, state=delta(initial, after))
            if rails:
                row["rails"] = rails
            if bindings:
                row["bindings"] = {"jobs": bindings}
        except (ValueError, TypeError) as exc:
            issues["jobs"] = str(exc)
            issues["state"] = "incomplete batch execution"
        for layer in self.capture.layers:
            if layer not in seen:
                issues[layer] = "no service calls observed"
        return row

    def measure(self, spec):
        seen = set()
        sample = observe(
            spec, lambda req: _invoke(self.app, req, self.capture, seen), self.snapshot
        )
        issues = sample.raw["issues"]
        if self.worker is not None:
            try:
                sample.jobs, sample.after = drain(
                    sample.raw.get("jobs"),
                    lambda msg: _invoke(self.worker, msg, self.capture, seen),
                    self.snapshot,
                    sample.before,
                    sample.after,
                    self.max_jobs,
                    bindings=sample.job_bindings,
                    rails=sample.rails,
                )
                sample.jobs.update(markers(sample.raw))
            except ValueError as exc:
                issues["jobs"] = str(exc)
                issues["state"] = "missing final worker state"
        for layer in self.capture.layers:
            if layer not in seen:
                issues.setdefault(layer, "no service calls observed")
        return sample
