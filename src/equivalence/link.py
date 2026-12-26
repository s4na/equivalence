"""Run our standard-library-only Go type checker outside the inspected tree."""

import json
import os
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from .model import Unsupported


def resolve(root, sources, *, sites=False):
    mod = root / "go.mod"
    if not sources or not mod.is_file() or mod.is_symlink():
        return "", {}
    match = re.search(
        r"(?m)^module\s+([a-zA-Z0-9_./-]+)", mod.read_text(encoding="utf8")
    )
    if not match:
        raise Unsupported("invalid module declaration")
    module = match[1]
    # Do not load the target's workspace configuration, plugins, or build scripts.
    env = {
        **os.environ,
        "GOENV": "off",
        "GOWORK": "off",
        "GO111MODULE": "off",
        "GOTOOLCHAIN": "local",
        "GOFLAGS": "",
        "CGO_ENABLED": "0",
        "GOPROXY": "off",
    }
    with TemporaryDirectory() as tmp:
        driver = Path(tmp) / "main.go"
        driver.write_bytes(
            Path(__file__).with_name("golink").joinpath("main.go").read_bytes()
        )
        try:
            run = subprocess.run(
                ["go", "run", "main.go"],
                cwd=tmp,
                env=env,
                input=json.dumps({"module": module, "files": sources, "sites": sites}),
                capture_output=True,
                text=True,
                check=True,
                timeout=120,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise Unsupported(
                "Go module analysis requires a working local Go toolchain"
            ) from exc
    return module, json.loads(run.stdout)


def verify_rails(root, entries):
    """Boot the explicitly trusted test application once for the selected routes."""
    command = [
        "ruby",
        "-r",
        "./config/environment",
        str(Path(__file__).with_name("inspect_rails.rb").resolve()),
    ]
    if (root / "Gemfile").exists():
        command = ["bundle", "exec", *command]
    try:
        run = subprocess.run(
            command,
            cwd=root,
            input=json.dumps(entries),
            text=True,
            env={**os.environ, "RAILS_ENV": "test", "RACK_ENV": "test"},
            capture_output=True,
            check=True,
            timeout=120,
        )
        result = json.loads(run.stdout)
        if (
            isinstance(result, list)
            and len(result) == len(entries)
            and all(
                reason is None or isinstance(reason, str) and reason
                for reason in result
            )
        ):
            return result
    except (ValueError, OSError, subprocess.SubprocessError):
        pass
    return ["Rails inspection failed"] * len(entries)
