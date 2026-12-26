"""Opt-in execution of trusted application test environments."""

import json
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from .model import Unsupported, require

NATIVE = Path(__file__).resolve().with_name("native")


def test_environment():
    return {**os.environ, "RAILS_ENV": "test", "RACK_ENV": "test"}


def rails_environment(root, *, custom=False):
    """Use the inspected app's bundle for automatic Rails launchers."""
    env = test_environment()
    root = root.resolve()
    if not custom and (root / "Gemfile").is_file():
        # Bundler can export both files independently. Keep version-specific
        # selections inside this app and let Bundler infer any missing path.
        for key in ("BUNDLE_GEMFILE", "BUNDLE_LOCKFILE"):
            value = env.pop(key, None)
            if value and (path := Path(value).resolve()).is_relative_to(root):
                env[key] = str(path)
        env.setdefault("BUNDLE_GEMFILE", str(root / "Gemfile"))
    return env


def invoke(root, command, *, env=None):
    try:
        result = subprocess.run(
            command,
            check=False,
            cwd=root,
            text=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=300,
            env={**(env or test_environment()), "GOWORK": "off"},
        )
    except (OSError, subprocess.SubprocessError) as e:
        raise Unsupported("could not run test command") from e
    if result.returncode:
        raise Unsupported(
            "test command failed (local diagnostics): "
            + "\n".join(
                line[:400]
                for line in result.stdout.splitlines()
                if not line.lstrip().startswith(("from ", "# "))
            )[-1800:]
        )
    return result.stdout


def rails_run(root, paths, command=None, example=None):
    root = Path(root).resolve()
    require((root / "config/environment.rb").is_file(), "expected Rails root")
    tmp = root / "tmp"
    require(not tmp.is_symlink(), "unexpected tmp symlink")
    tmp.mkdir(exist_ok=True)
    cmd = (
        shlex.split(command)
        if command
        else (["bundle", "exec", "ruby"] if (root / "Gemfile").exists() else ["ruby"])
    )
    env = rails_environment(root, custom=bool(command))
    with TemporaryDirectory(dir=tmp) as d:
        work = Path(d)
        script = work / "observe.rb"
        shutil.copyfile(NATIVE / "observe.rb", script)
        shutil.copy(NATIVE / "input_observations.rb", work)
        shutil.copy(NATIVE / "boundary_events.rb", work)
        shutil.copy(NATIVE / "callback_trace.rb", work)
        shutil.copy(NATIVE / "notification_trace.rb", work)
        shutil.copy(NATIVE / "notification_topics.json", work)
        shutil.copy(NATIVE / "rails_trace.rb", work)
        shutil.copy(NATIVE / "dispatch_trace.rb", work)
        shutil.copy(NATIVE / "dispatch_sites.rb", work)
        shutil.copy(NATIVE / "result_events.rb", work)
        (work / "requests.json").write_text(json.dumps(paths))
        if example:
            require(
                re.fullmatch(r"[a-zA-Z0-9_/-]+_spec\.rb:\d+", example)
                and example.startswith("spec/"),
                "select a single spec example by file and line",
            )
            hook = work / "hook.rb"
            hook.write_text(
                "RSpec.configure { |c| c.prepend_after(:example) { require_relative 'observe' } }\n"
            )
            invoke(
                root,
                [
                    *(cmd if command else ["bundle", "exec", "rspec"]),
                    "--require",
                    "./" + str(hook.relative_to(root)),
                    example,
                ],
                env=env,
            )
        else:
            invoke(root, [*cmd, str(script.relative_to(root))], env=env)
        return json.loads((work / "events.json").read_text())


def go_target(root, package):
    """Use an existing test mux or a straight-line default mux bootstrap."""
    folder = (root / package).resolve() if package else root
    require(folder.is_relative_to(root), "test package must be in module")
    tests = sorted(folder.glob("*_test.go") if package else folder.rglob("*_test.go"))
    targets = []
    for f in tests:
        if f.is_symlink() or "vendor" in f.parts:
            continue
        src = f.read_text()
        match = re.search(r"(?m)^var\s+(\w+)\s*=\s*http.NewServeMux\(\)", src)
        if match and "func TestMain(" in src:
            targets.append((f, re.search(r"(?m)^package (\w+)", src)[1], match[1], ""))
    if not targets:
        for f in sorted(folder.glob("*.go") if package else folder.rglob("*.go")):
            if f.is_symlink() or "vendor" in f.parts or f.name.endswith("_test.go"):
                continue
            src = f.read_text()
            start = re.search(
                r"(?m)^func main\(\)\s*\{((?:\s*http\.HandleFunc\([^\n]+\)\s*\n)+)", src
            )
            if start:
                targets.append(
                    (
                        f,
                        "main",
                        "eqDefaultMux()",
                        "\nfunc eqDefaultMux() http.Handler {"
                        + start[1]
                        + "\nreturn http.DefaultServeMux\n}\n",
                    )
                )
    require(
        len(targets) == 1,
        "expected one Go test mux or default mux bootstrap, select --go-package",
    )
    return targets[0]


def go_run(root, paths, command=None, package=None, tags=None):
    root = Path(root).resolve()
    if not (root / "go.mod").is_file():
        mods = [p for p in root.glob("*/go.mod") if not p.is_symlink()]
        require(len(mods) == 1, "select a Go module root")
        root = mods[0].parent
    module = re.search(
        r"(?m)^module\s+([a-zA-Z0-9_./-]+)", (root / "go.mod").read_text()
    )
    require(module, "invalid module")
    f, pkg, mux, extra = go_target(root, package)
    relative = f.parent.relative_to(root)
    cmd = shlex.split(command or "go")
    with TemporaryDirectory(dir=root, prefix="eqwork") as temp:
        work = Path(temp)
        key = work.name
        shutil.copytree(NATIVE / "probe", work / "probe")
        # Use the host's Go parser only. Test compilation runs in the target environment.
        with TemporaryDirectory() as tool:
            script = Path(tool) / "rewrite.go"
            shutil.copyfile(NATIVE / "rewrite.go", script)
            files = json.loads(invoke(root, ["go", "run", str(script), key, module[1]]))
        if extra:
            with (root / files[str(f.relative_to(root))]).open("a") as out:
                out.write(extra)
        test = work / "driver.go"
        dest = os.path.relpath(work / "events.json", f.parent)
        test.write_text(f'''package {pkg}
import (
 "testing"
 "path/filepath"
 eqprobe "{module[1]}/{key}/probe"
)
var eqDestination,eqPathError=filepath.Abs({json.dumps(dest)})
func TestEquivalenceTrace(t *testing.T){{
 if eqPathError!=nil{{t.Fatal(eqPathError)}}
 if err:=eqprobe.Run({mux},[]string{{{",".join(json.dumps(p) for p in paths)}}},eqDestination);err!=nil{{t.Fatal(err)}}
}}
''')
        files[str(relative / (key + "_test.go"))] = str(test.relative_to(root))
        (work / "files.json").write_text(json.dumps({"Replace": files}))
        invoke(
            root,
            [
                *cmd,
                "test",
                "-count=1",
                "-vet=off",
                "-overlay=" + key + "/files.json",
                "-run",
                "^TestEquivalenceTrace$",
                *(["-tags=" + tags] if tags else []),
                "./" + str(relative),
            ],
        )
        return json.loads((work / "events.json").read_text())
