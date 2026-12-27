"""Check file reproducibility for partial Shifter projects independently of bindings."""

import re
import subprocess
from collections import Counter
from pathlib import Path

from .model import Unsupported, require
from .observation_json import read_json
from .shifter_bindings import registered_assignments
from .shifter_snapshot import snapshots
from .shifter_source import generate, same_files, tool_environment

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


def _arguments(inputs, target, package, sql_root, schema, table):
    source = inputs.source
    args = ["project", "--partial"]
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


def _coverage(directory, manifest):
    application = manifest.get("application")
    target = manifest["target"]
    require(
        isinstance(application, dict)
        and application.get("origin") == ("rails" if target == "to-go" else "go"),
        "missing application plan or inconsistent direction",
    )
    assignments = registered_assignments(
        directory, {**application, "target": target}, partial=True
    )
    endpoints = sum(endpoint is not None for _, _, endpoint in assignments)
    coverage = {
        "routes": len(assignments),
        "endpoints": endpoints,
        "manual": len(assignments) - endpoints,
        "issues": len(application["issues"]),
    }
    patterns = Counter(key for key, _, _ in assignments)
    repeated = [count for count in patterns.values() if count > 1]
    if repeated:
        coverage["ambiguous_patterns"] = len(repeated)
        coverage["ambiguous_routes"] = sum(repeated)
    return coverage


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
):
    """The result deliberately contains no application identifiers or candidate routes."""
    report = {"version": 1, "scope": _SCOPE, "result": "unknown"}
    if require_endpoints:
        report["scope"] = (
            "Regenerated files and registered endpoint assignments only. "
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
            target = manifest.get("target")
            args = _arguments(inputs, target, package, sql_root, schema, table)
            work = inputs.source.parent
            dest = work / "regenerated"
            generate(
                inputs.shifter, [*args, dest], work, tool_environment(work, inputs.ruby)
            )
            require(
                same_files(app, dest), "source did not reproduce the generated files"
            )
            report["target"] = target
            report["files"] = sum(p.is_file() for p in app.rglob("*"))
            if require_endpoints:
                coverage = _coverage(app, manifest)
                report["coverage"] = coverage
                require(
                    not coverage.get("ambiguous_patterns"), "ambiguous generated route"
                )
                require(
                    not coverage["manual"] and not coverage["issues"],
                    "manual routes or unresolved application issues",
                )
            return {**report, "result": "reproduced"}
    except Unsupported as exc:
        return {**report, "reason": str(exc)}
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
        return {**report, "reason": "failed to read or regenerate project"}
