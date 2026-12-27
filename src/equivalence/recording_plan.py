"""Validate case, command and delivery options before opening fixtures."""

import shlex

from . import batches
from .delivery import validate
from .model import require


def validate_cases(
    cases,
    *,
    standalone,
    variants,
    clone,
    columns,
    required_paths,
    max_jobs,
    job_timeout,
):
    require(isinstance(cases, dict) and cases, "expected named cases")
    if standalone:
        require(
            not (variants or clone or columns or required_paths),
            "source trials require HTTP requests",
        )
        require(
            all(
                isinstance(name, str) and name.strip() and batches.descriptor(spec)
                for name, spec in cases.items()
            ),
            "expected named batches with kind and args",
        )
    require(not (clone and variants), "choose variants or a disposable clone")
    require(bool(clone) == bool(columns), "use --explore and --column together")
    require(
        not required_paths or clone or variants, "source expectations require trials"
    )
    require(
        all(isinstance(p, str) and p.startswith("/") for p in required_paths),
        "expected HTTP JSON pointers",
    )
    require(1 <= max_jobs <= 1024 and 1 <= job_timeout <= 3600, "invalid worker limits")
    for spec in () if standalone else cases.values():
        if (
            not isinstance(spec, dict)
            or not isinstance(spec.get("method"), str)
            or not spec["method"]
            or not isinstance(spec.get("path"), str)
            or not spec["path"].startswith("/")
            or spec["path"].startswith("//")
            or ((variants or clone) and spec["method"] != "GET")
        ):
            raise ValueError("expected local paths and GET-only source trials")


def fixture_commands(
    command, database, variants, clone, worker, redis_port, search_port, timeline
):
    pairs = [(command, database), *variants]
    if clone:
        pairs.append(clone)
    commands = [(shlex.split(app), shlex.split(db)) for app, db in pairs]
    if any(not app or not db for app, db in commands) or (
        worker is not None and not shlex.split(worker)
    ):
        raise ValueError("expected driver and MySQL commands")

    def ports(value):
        if value is None:
            return [None] * len(commands)
        values = value if isinstance(value, (tuple, list)) else [value]
        require(
            all(type(p) is int and 0 < p < 65536 for p in values)
            and len(values) == len(set(values)) == len(commands),
            "provide a distinct loopback port per fixture for each recorded service",
        )
        return values

    redis, search = ports(redis_port), ports(search_port)
    require(not (set(redis) & set(search) - {None}), "service ports overlap")
    require(not timeline or redis_port or search_port, "timeline needs a service port")
    return commands, redis, search


def validate_deliveries(deliveries, cases, variants, clone):
    require(
        isinstance(deliveries, dict) and deliveries.keys() == cases.keys(),
        "provide delivery expectations for every case",
    )
    require(not variants and not clone, "delivery checks need isolated cases")
    for expected in deliveries.values():
        validate(expected)
