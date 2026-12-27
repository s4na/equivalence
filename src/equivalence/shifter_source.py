"""Reproduce generated files with a trusted local generator."""

import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from .inventory import scan_routes
from .model import require
from .observation_json import read_json
from .shifter_options import application_options


def project_plan(directory):
    """Only complete default projects qualify for whole-server inspection."""
    report = read_json((directory / "shifter-project.json").read_bytes())
    require(
        not (directory / "shifter.json").exists()
        and isinstance(report, dict)
        and report.get("target") in ("to-go", "to-rails")
        and isinstance(report.get("application"), dict)
        and report["application"].get("issues") == []
        and isinstance(report.get("parts"), dict)
        and all(
            isinstance(part, dict)
            and type(part.get("issues")) is int
            and part["issues"] == 0
            for part in report["parts"].values()
        ),
        "incomplete or ambiguous Shifter project",
    )
    application_options(directory, report, project=True)
    return {**report["application"], "target": report["target"]}


def source_inventory(source, origin, *, production):
    if origin != "go":
        return scan_routes(source, production=production)
    # Nested packages register their own routes. Do not add files to the
    # source snapshot when the selected package is below its root.
    with TemporaryDirectory() as isolated:
        for file in source.iterdir():
            if (
                file.is_file()
                and file.suffix == ".go"
                and not file.name.startswith(("_", "."))
            ):
                (Path(isolated) / file.name).hardlink_to(file)
        return scan_routes(isolated)


def _source_routes(source, origin, *, production):
    keys, stats = source_inventory(source, origin, production=production)
    require(
        stats["language"] == ("go" if origin == "go" else "ruby")
        and not any(
            stats[name] for name in ("unsupported", "syntax_errors", "duplicates")
        )
        and keys,
        "incomplete source route evidence",
    )
    return keys


def same_files(original, rebuilt):
    if rebuilt.is_symlink() or not rebuilt.is_dir():
        return False
    files = {p.name: p for p in original.iterdir()}
    if set(files) != {p.name for p in rebuilt.iterdir()}:
        return False
    for name, file in files.items():
        other = rebuilt / name
        if file.is_dir():
            if not same_files(file, other):
                return False
        elif (
            other.is_symlink()
            or not other.is_file()
            or other.stat().st_size != file.stat().st_size
            or other.read_bytes() != file.read_bytes()
        ):
            return False
    return True


def tool_environment(directory, ruby):
    path = os.defpath
    if ruby is not None:
        # Shifter invokes Ruby by name. Expose only the explicitly selected binary.
        tools = directory / "tools"
        tools.mkdir()
        (tools / "ruby").symlink_to(ruby)
        path = str(tools)
        require(os.pathsep not in path, "invalid temporary executable search path")
    return {"PATH": path, "TMPDIR": str(directory), "LC_ALL": "C.UTF-8"}


def generate(shifter, arguments, work, env):
    result = subprocess.run(
        [shifter, *arguments],
        cwd=work,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=30,
        check=False,
    )
    require(result.returncode == 0, "Shifter could not regenerate the output")


def reproduced_files(inputs, arguments):
    """Run one conversion in the snapshot and return a count only on an exact match."""
    work = inputs.source.parent
    dest = work / "regenerated"
    generate(
        inputs.shifter, [*arguments, dest], work, tool_environment(work, inputs.ruby)
    )
    app = inputs.apps[0]
    require(same_files(app, dest), "source did not reproduce the generated files")
    return sum(p.is_file() for p in app.rglob("*"))


def reproduce(inputs, document, mode):
    """Return route evidence only after reproducing every generated file."""
    source = inputs.source
    origin = document.get("origin")
    require(
        origin in ("go", "rails")
        and not (source / "shifter.json").exists()
        and not (source / "shifter-project.json").exists(),
        "expected original Go or Rails source",
    )
    require(
        origin != "rails" or inputs.ruby is not None,
        "Rails source requires an explicit Ruby executable",
    )
    first = "to-go" if origin == "rails" else "to-rails"
    directions = [first]
    if document["target"] != first:
        require(mode == "app", "unsupported project direction")
        directions.append(document["target"])
    production = document.get("production") is True
    routes = _source_routes(source, origin, production=production)
    work = source.parent
    env = tool_environment(work, inputs.ruby)
    for index, direction in enumerate(directions):
        destination = work / f"regenerated{index}"
        options = ["--production"] if production and index == 0 else []
        generate(
            inputs.shifter, [mode, *options, direction, source, destination], work, env
        )
        source = destination
    require(
        same_files(inputs.apps[0], source),
        "source did not reproduce the generated files",
    )
    return routes
