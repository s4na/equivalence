"""Coordinate request and batch captures over isolated fixtures and services."""

from contextlib import ExitStack
from functools import partial

from . import recording_plan
from .delivery import receiver
from .driver import driver
from .fixtures import explore, plan_trials
from .observation_json import read_json
from .recording_target import Target as _Target
from .samples import Sample, observe, stable_record, with_sources
from .state import MySQLSnapshot, fingerprint, mysql_reader

# Keep the capture API available from its original module.
__all__ = [
    "MySQLSnapshot",
    "Sample",
    "driver",
    "fingerprint",
    "mysql_reader",
    "observe",
    "read_json",
    "record_cases",
    "with_sources",
]


def _observe_delivery(sink, *, drain_jobs):
    """Seal on the final reply, before taking snapshots or waiting for exit."""
    pending = 1

    def observe(send, message):
        nonlocal pending
        reply = send(message)
        if not isinstance(reply, dict):
            sink.gap("invalid operation reply")
            return reply
        acknowledgement = reply.pop("delivery", None)
        if (
            not isinstance(acknowledgement, dict)
            or acknowledgement.keys() != {"token", "completed"}
            or acknowledgement.get("completed") is not True
            or acknowledgement.get("token") != sink.env["EQUIV_DELIVERY_TOKEN"]
        ):
            sink.gap("missing operation acknowledgement")
        children = reply.get("jobs", [])
        if not isinstance(children, list) or (children and not drain_jobs):
            sink.gap("unobserved child work")
        elif drain_jobs:
            pending += len(children)
        pending -= 1
        if pending == 0:
            sink.seal(acknowledgement)
        return reply

    return observe


def _collect(
    cases, primary, others, *, standalone, clone, columns, max_trials, required_paths
):
    result = {}
    for name, spec in cases.items():
        if standalone:
            result[name] = primary.batch(spec)
            continue
        sample = primary.measure(spec)
        if not others:
            result[name] = sample.record()
            continue
        repeat = primary.measure(spec)
        if clone:
            target = others[0]
            # Verify the unchanged control before varying a single cell.
            try:
                stable_record(sample, repeat, None)
                stable_record(sample, target.measure(spec), None)
            except ValueError as exc:
                row = with_sources(sample, repeat, [])
                row["issues"]["sources"] = str(exc)
                result[name] = row
                continue
            trials = explore(
                sample.before,
                target.snapshot,
                columns,
                max_trials,
                partial(target.measure, spec),
                baseline_reader=primary.snapshot,
            )
        else:
            trials = [(t.measure(spec), t.measure(spec)) for t in others]
        result[name] = with_sources(
            sample, repeat, trials, required_paths=required_paths
        )
    return result


def record_cases(
    cases,
    command,
    database,
    variants=(),
    *,
    redis_port=None,
    search_port=None,
    timeline=False,
    worker=None,
    max_jobs=64,
    job_timeout=90,
    clone=None,
    columns=(),
    max_trials=16,
    required_paths=(),
    standalone=False,
    deliveries=None,
):
    """Run trusted local drivers serially against isolated synthetic fixtures."""
    recording_plan.validate_cases(
        cases,
        standalone=standalone,
        variants=variants,
        clone=clone,
        columns=columns,
        required_paths=required_paths,
        max_jobs=max_jobs,
        job_timeout=job_timeout,
    )
    commands, redis, search = recording_plan.fixture_commands(
        command, database, variants, clone, worker, redis_port, search_port, timeline
    )
    if deliveries is not None:
        recording_plan.validate_deliveries(deliveries, cases, variants, clone)
    readers = [mysql_reader(db) for _, db in commands]
    if clone:
        plan_trials(
            readers[0](), readers[1], columns, max_trials, baseline_reader=readers[0]
        )
    launch = partial(
        _Target.launch,
        worker=worker,
        max_jobs=max_jobs,
        timeline=timeline,
        job_timeout=job_timeout,
        standalone=standalone,
    )
    if deliveries is not None:
        result = {}
        for name, spec in cases.items():
            # Keep the receiver open until the application and worker have exited.
            with receiver(deliveries[name]) as sink, ExitStack() as scope:
                # Share the pending count across the foreground and the worker.
                observer = _observe_delivery(
                    sink, drain_jobs=standalone or worker is not None
                )
                target = launch(
                    scope,
                    commands[0][0],
                    readers[0],
                    redis[0],
                    search[0],
                    extra_env=sink.env,
                    observe_calls=observer,
                )
                row = (
                    target.batch(spec) if standalone else target.measure(spec).record()
                )
            row["delivery"] = sink.report()
            result[name] = row
        return result

    with ExitStack() as stack:
        primary, *others = [
            launch(stack, app, reader, r, s)
            for (app, _), reader, r, s in zip(
                commands, readers, redis, search, strict=True
            )
        ]
        return _collect(
            cases,
            primary,
            others,
            standalone=standalone,
            clone=clone,
            columns=columns,
            max_trials=max_trials,
            required_paths=required_paths,
        )
