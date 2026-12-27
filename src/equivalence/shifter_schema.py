"""Verify a reproducible DDL script against its independent source inventory."""

import subprocess

from .model import Unsupported, require
from .schema_ddl import read_ddl
from .schema_rails import read_schema
from .shifter_snapshot import snapshots
from .shifter_source import reproduced_files

_SCOPE = (
    "Reproduced schema file and static declarations only. "
    "Initialization, constraints at runtime and stored data are unverified."
)
_UNREADABLE = (
    Unsupported,
    OSError,
    ValueError,
    RecursionError,
    LookupError,
    TypeError,
    AttributeError,
)


def _compare(source, app):
    initializer = source / "config/initializers/inflections.rb"
    rules = initializer.read_bytes().decode() if initializer.exists() else ""
    original = read_schema((source / "db/schema.rb").read_bytes().decode(), rules)
    generated = read_ddl((app / "schema.sql").read_bytes().decode())
    return {
        "source": original.counts(),
        "generated": generated.counts(),
        "differences": original.differences(generated),
    }


def schema_gaps(source, app):
    """Keep route evidence even if the schema cannot be compared."""
    if not (source / "db/schema.rb").exists() and not (app / "schema.sql").exists():
        return None
    try:
        return _compare(source, app)["differences"]
    except _UNREADABLE:
        return {"unavailable": True}


def reproduce_schema(root, executable, *, source, ruby):
    report = {"version": 1, "scope": _SCOPE, "result": "unknown"}
    try:
        require(source is not None and ruby is not None, "missing schema input")
        with snapshots([root], executable, source=source, ruby=ruby) as inputs:
            app = inputs.apps[0]
            require(
                list(app.iterdir()) == [app / "schema.sql"]
                and (app / "schema.sql").is_file(),
                "expected one schema script",
            )
            report["files"] = reproduced_files(
                inputs, ["schema", "to-sqlite", inputs.source]
            )
            report.update(_compare(inputs.source, app))
            report["result"] = (
                "different" if any(report["differences"].values()) else "reproduced"
            )
    except (*_UNREADABLE, subprocess.SubprocessError):
        report["reason"] = "could not reproduce or independently read the schema"
    return report
