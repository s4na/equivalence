"""Run targeted, single-site mutations in independent copies of the Python sources."""

import argparse
import json
import os
import subprocess
import sys
import tomllib
import unittest
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
SOURCE = Path("src/equivalence")
SUITES = ROOT / "tests/mutations"


class Result(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.started = []

    def startTest(self, test):
        self.started.append(test.id())
        super().startTest(test)


def run_tests(target, names):
    """Child process. Report the identities of the tests actually run."""
    here = Path.cwd()
    suite = unittest.TestSuite()
    for name in names:
        tests = unittest.defaultTestLoader.loadTestsFromName(name)
        if not tests.countTestCases():
            raise ValueError(f"No tests in {name}")
        suite.addTests(tests)
    result = Result()
    suite.run(result)
    if result.errors:
        raise RuntimeError(result.errors[0][1])
    if result.skipped or result.expectedFailures or result.unexpectedSuccesses:
        raise RuntimeError("Skipped tests or expected failures are not supported")
    if target and f"equivalence.{target}" not in sys.modules:
        raise RuntimeError(f"Did not import the mutated module {target}")
    for name, module in sys.modules.items():
        project = (
            name in names or name == "equivalence" or name.startswith("equivalence.")
        )
        if project and not Path(module.__file__).resolve().is_relative_to(here):
            raise RuntimeError(f"Loaded {name} from outside the test copy")
    failures = [test.id() for test, _ in result.failures]
    return result.started, failures


def execute(files, tests, target=""):
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / SOURCE / "native").mkdir(parents=True)
        (root / "tests").mkdir()
        for relative, content in files.items():
            (root / relative).write_text(content, encoding="utf-8")
        env = dict(
            os.environ,
            PYTHONPATH=os.pathsep.join(str(root / sub) for sub in ("src", "tests")),
            PYTHONHASHSEED="0",
            PYTHONDONTWRITEBYTECODE="1",
            TMPDIR=tmp,
        )
        child = subprocess.run(
            [sys.executable, "-B", "-P", __file__, "--trial", target, *tests],
            check=False,
            cwd=root,
            env=env,
            text=True,
            capture_output=True,
            timeout=40,
        )
        if child.returncode:
            raise RuntimeError(
                child.stderr[-1000:] or f"Exited with {child.returncode}"
            )
        return json.loads(child.stdout)


def check_suite(path):
    spec = tomllib.loads(path.read_text(encoding="utf-8"))
    tests, mutations = spec["tests"], spec["mutations"]
    if (
        not isinstance(tests, list)
        or not tests
        or not all(
            isinstance(name, str) and name.isidentifier() and name.startswith("test_")
            for name in tests
        )
    ):
        raise ValueError("Expected a nonempty list of test module names")
    if not isinstance(mutations, list) or not mutations:
        raise ValueError("No mutations declared")
    seen = set()
    for entry in mutations:
        if (
            not isinstance(entry, list)
            or len(entry) != 5
            or not all(isinstance(item, str) for item in entry)
        ):
            raise ValueError("Expected [area, module, intent, original, replacement]")
        area, module, intent, old, new = entry
        if not (area and module.isidentifier() and intent and old and old != new):
            raise ValueError(f"Invalid mutation {entry}")
        key = (module, old, new)
        if key in seen:
            raise ValueError(f"Repeated mutation in {module}")
        seen.add(key)

    # Both the baseline and every mutant start from the same immutable snapshot.
    paths = [*(ROOT / SOURCE).glob("*.py"), *(ROOT / "tests").glob("*.py")]
    paths.extend((ROOT / SOURCE).glob("native/*.json"))
    files = {
        p.relative_to(ROOT): p.read_text(encoding="utf-8")
        for p in paths
        if not p.is_symlink()
    }
    baseline, failures = execute(files, tests)
    if failures or not baseline:
        raise ValueError(f"The unchanged suite must pass first. Failures {failures}")
    print(f"{path.stem} baseline passed {len(baseline)} tests", flush=True)

    def trial(entry):
        _area, module, _intent, old, new = entry
        relative = SOURCE / f"{module}.py"
        try:
            source = files[relative]
            if source.count(old) != 1:
                raise ValueError(
                    f"Expected one mutation site, found {source.count(old)}"
                )
            changed = source.replace(old, new)
            compile(changed, str(relative), "exec")
            started, failed = execute(files | {relative: changed}, tests, module)
            if started != baseline:
                raise ValueError("Tests changed between runs")
            if failed:
                return "killed", failed[0]
            return "survived", ""
        except (
            OSError,
            ValueError,
            KeyError,
            RuntimeError,
            SyntaxError,
            subprocess.TimeoutExpired,
        ) as exc:
            return "invalid", str(exc)

    counts = Counter()
    with ThreadPoolExecutor(max_workers=3) as pool:
        for entry, (status, detail) in zip(
            mutations, pool.map(trial, mutations), strict=True
        ):
            area, module, intent, *_ = entry
            counts[status] += 1
            print(f"{status} [{area}] {module} - {intent} {detail}".rstrip())
    print(
        f"{path.stem} killed {counts['killed']}/{len(mutations)}, "
        f"survived {counts['survived']}, invalid {counts['invalid']}"
    )
    return counts["killed"] == len(mutations)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suites", nargs="*", help="suite names, default all")
    parser.add_argument("--shard", type=int, choices=(1, 2), help="CI half to run")
    args = parser.parse_args()
    names = args.suites
    suites = {path.stem: path for path in sorted(SUITES.glob("*.toml"))}
    if not suites or set(names) - suites.keys():
        parser.error(f"Available suites: {', '.join(suites)}")
    selected = names or list(suites)
    if args.shard:
        selected = selected[args.shard - 1 :: 2]
        if not selected:
            parser.error("empty mutation shard")
    return int(not all(check_suite(suites[name]) for name in selected))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--trial"]:
        # Keep the control channel separate from output written by test cases.
        with redirect_stdout(sys.stderr):
            report = run_tests(sys.argv[2], sys.argv[3:])
        print(json.dumps(report))
    else:
        raise SystemExit(main())
