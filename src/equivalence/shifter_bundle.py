"""Verify a private snapshot of a generated application with an explicit local CLI."""

import hashlib
import os
import subprocess
from contextlib import contextmanager

from .model import require
from .observation_json import observation_key, read_json
from .shifter_options import application_options
from .shifter_snapshot import snapshots
from .shifter_source import project_plan, reproduce

_TARGETS = {
    "to-go": ("main.go", "//", "to-rails"),
    "to-rails": ("config/environment.rb", "#", "to-go"),
}


def _manifest(directory):
    require(
        not (directory / "shifter-project.json").exists(),
        "editable projects have no reversible application evidence",
    )
    path = directory / "shifter.json"
    require(path.is_file(), "missing Shifter application manifest")
    raw = path.read_bytes()
    doc = read_json(raw)
    require(
        isinstance(doc, dict)
        and doc.get("format") == "shifter-app-v1"
        and doc.get("target") in tuple(_TARGETS)
        and doc.get("origin") in ("go", "rails"),
        "unsupported Shifter application",
    )
    entry, prefix, direction = _TARGETS[doc["target"]]
    seal = f"{prefix} shifter.json SHA-256: {hashlib.sha256(raw).hexdigest()}\n"
    require((directory / entry).read_bytes().endswith(seal.encode()), "stale manifest")
    application_options(directory, doc, project=False)
    return doc, direction


def _verify(tool, directory, direction, document):
    # A reverse inspection with no destination asks Shifter to regenerate and
    # compare every file. A manifest digest alone cannot detect edited handlers.
    result = subprocess.run(
        [tool, "app", direction, directory],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        cwd=directory.parent,
        env={"PATH": os.defpath, "TMPDIR": str(directory.parent)},
        timeout=30,
        check=False,
    )
    require(result.returncode == 0, "Shifter could not verify generated files")
    expected = {k: v for k, v in document.items() if k not in ("target", "format")}
    require(
        observation_key(read_json(result.stdout)) == observation_key(expected),
        "Shifter returned a different application plan",
    )


@contextmanager
def verified_bundles(roots, executable, *, source=None, ruby=None):
    """Verify the private copies used for all route and plan comparisons."""
    with snapshots(roots, executable, source=source, ruby=ruby) as inputs:
        app = inputs.apps[0]
        if inputs.source is not None and (app / "shifter-project.json").is_file():
            project = project_plan(app)
            yield [(app, project, reproduce(inputs, project, "project"))]
            return
        applications = [(d, *_manifest(d)) for d in inputs.apps]
        for directory, document, direction in applications:
            _verify(inputs.shifter, directory, direction, document)
        routes = None
        if inputs.source is not None:
            routes = reproduce(inputs, applications[0][1], "app")
        yield [(directory, doc, routes) for directory, doc, _ in applications]
