"""Check file reproducibility for partial Shifter projects independently of bindings."""

import re
import subprocess
from pathlib import Path

from .model import Unsupported, require
from .observation_json import read_json
from .shifter_coverage import project_coverage
from .shifter_gaps import audit
from .shifter_options import application_options
from .shifter_snapshot import snapshots
from .shifter_source import reproduced_files

_SCOPE = "Generated files only. Route coverage, dispatch and runtime behavior are unverified."


def _inside(root, name, *, file=False):
    path = Path(name)
    require(
        not path.is_absolute() and ".." not in path.parts,
        "expected a source-relative input",
    )
    target = root / path
    require(target.is_file() if file else target.is_dir(), "missing source input")
    return target


def _arguments(inputs, manifest, package, sql_root, schema, table):
    source = inputs.source
    target = manifest.get("target")
    options = application_options(inputs.apps[0], manifest, project=True)
    args = ["project", *options, "--partial"]
    if target == "to-go":
        require(
            inputs.ruby is not None, "Rails source requires an explicit Ruby executable"
        )
        require(
            all(x is None for x in (package, sql_root, schema, table)),
            "unexpected Go options",
        )
    else:
        require(
            target == "to-rails",
            "unexpected project direction",
        )
        if sql_root is not None:
            args.extend(["--sql-root", _inside(source, sql_root)])
        if schema is not None:
            require(
                inputs.ruby is not None,
                "schema checks require an explicit Ruby executable",
            )
            args.extend(["--schema", _inside(source, schema, file=True)])
        if table is not None:
            require(
                re.fullmatch(r"[A-Za-z_]\w*", table, re.ASCII), "invalid Go table name"
            )
            args.extend(["--table", table])
        if package is not None:
            source = _inside(source, package)
    for root in {source, inputs.source}:
        require(
            not (root / "shifter.json").exists()
            and not (root / "shifter-project.json").exists(),
            "expected original source",
        )
    return [*args, target, source]


def reproduce_project(
    root,
    executable,
    *,
    source,
    ruby=None,
    package=None,
    sql_root=None,
    schema=None,
    table=None,
    require_endpoints=False,
    audit_gaps=False,
    evidence=None,
    test_plan=None,
):
    """The result deliberately contains no application identifiers or candidate routes."""
    report = {"version": 1, "scope": _SCOPE, "result": "unknown"}
    audit_gaps = audit_gaps or evidence is not None or test_plan is not None
    if require_endpoints or audit_gaps:
        report["scope"] = (
            "Regenerated files and registered route assignments only. "
            "Source completeness, dispatch and runtime behavior are unverified."
        )
    try:
        require(source is not None, "expected original source")
        with snapshots([root], executable, source=source, ruby=ruby) as inputs:
            app = inputs.apps[0]
            manifest = read_json((app / "shifter-project.json").read_bytes())
            require(
                isinstance(manifest, dict) and not (app / "shifter.json").exists(),
                "ambiguous project",
            )
            args = _arguments(inputs, manifest, package, sql_root, schema, table)
            report["files"] = reproduced_files(inputs, args)
            report["target"] = manifest["target"]
            if require_endpoints or audit_gaps:
                report["coverage"], reason = project_coverage(app, manifest)
                if audit_gaps:
                    gap = audit(
                        report,
                        app,
                        args[-1],
                        evidence,
                        test_plan=test_plan,
                        manifest=manifest,
                        table=table,
                    )
                    reason = reason or gap
                if reason:
                    return {**report, "reason": reason}
            return {**report, "result": "reproduced"}
    except Unsupported as exc:
        return {**report, "reason": str(exc)}
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
        return {**report, "reason": "failed to read or regenerate project"}
