"""Exercise module measurements and the comparison policy on synthetic sources."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts.module_checks.focus import focus
from scripts.module_checks.graph import cycle_edges, reverse
from scripts.module_checks.metrics import measure
from scripts.module_checks.policy import regressions


def package(**sources):
    return measure(
        {Path("src/equivalence", name + ".py"): text for name, text in sources.items()}
    )


class Measurements(unittest.TestCase):
    def test_focus_lists_sources_direct_contracts_and_unique_reachable_names(self):
        modules = package(
            __init__="from . import api",
            api="from . import left, right",
            left="from . import data",
            right="from . import data",
            data="from . import left",
            standalone="",
        )
        data = focus(modules, "equivalence.api")
        self.assertEqual(data["file"], "src/equivalence/api.py")
        self.assertEqual(data["imports"], ["equivalence.left", "equivalence.right"])
        self.assertEqual(data["imported_by"], ["equivalence"])
        self.assertEqual(
            data["dependencies"],
            ["equivalence.data", "equivalence.left", "equivalence.right"],
        )
        data = focus(modules, "equivalence.data")
        self.assertEqual(data["dependencies"], ["equivalence.left"])
        self.assertEqual(len(data["dependents"]), 4)
        self.assertEqual(
            focus(modules, "equivalence")["file"], "src/equivalence/__init__.py"
        )
        with self.assertRaises(ValueError):
            focus(modules, "equivalence.absent")

    def test_imports_resolve_aliases_subpackages_and_local_imports(self):
        modules = package(
            __init__="from .other import value",
            other="",
            **{
                "sub/__init__": "from . import nested",
                "sub/nested": (
                    "import os, equivalence.other as dep\n"
                    "from .. import other, value\n"
                    "from unknown import other\n"
                    "def read():\n"
                    "    from equivalence import tool\n"
                    "    return tool.run()\n"
                ),
                "tool": "",
            },
        )
        edges = {name: module.imports for name, module in modules.items()}
        self.assertEqual(edges["equivalence.sub"], {"equivalence.sub.nested"})
        self.assertEqual(
            edges["equivalence.sub.nested"],
            {"equivalence.other", "equivalence", "equivalence.tool"},
        )
        self.assertEqual(
            reverse(edges)["equivalence.other"],
            {"equivalence", "equivalence.sub.nested"},
        )

    def test_qualified_function_sizes_and_disconnected_definitions(self):
        source = (
            "class Store:\n"
            "    @staticmethod\n"
            "    async def read():\n"
            "        def normalize():\n"
            "            return 1\n"
            "        return normalize()\n"
            "\n"
            "def read(): return Store()\n"
            "def publish(): return read()\n"
            "class Separate: pass\n"
        )
        modules = package(sample=source, empty="")
        module = modules["equivalence.sample"]
        self.assertEqual(module.lines, 10)
        self.assertEqual(
            module.functions,
            {"Store.read": 5, "Store.read.normalize": 2, "read": 1, "publish": 1},
        )
        self.assertEqual(module.groups, 2)
        self.assertEqual(modules["equivalence.empty"].groups, 0)

    def test_cycles_exclude_incoming_and_outgoing_edges(self):
        self.assertEqual(
            cycle_edges(
                {"a": {"b"}, "b": {"c"}, "c": {"d", "e"}, "d": {"b"}, "e": set()}
            ),
            {("b", "c"), ("c", "d"), ("d", "b")},
        )


class Comparison(unittest.TestCase):
    def test_limits_are_inclusive_and_each_regression_stands_alone(self):
        def sample(file_lines, function_lines):
            return package(
                source="#\n" * file_lines,
                other="def run():\n" + "    pass\n" * (function_lines - 1),
            )

        at_limit = sample(500, 100)
        over = sample(501, 101)
        self.assertEqual(regressions(package(blank=""), at_limit), [])
        self.assertEqual(len(regressions(at_limit, over)), 2)
        self.assertEqual(regressions(over, over), [])
        self.assertEqual(regressions(over, at_limit), [])
        self.assertEqual(
            regressions(over, sample(500, 102)),
            ["equivalence.other:run lines = 102 (limit 100, was 101)"],
        )

    def test_new_import_target_can_change_unchanged_importer(self):
        parts = {f"m{i}": "" for i in range(8)}
        parts["reader"] = "from . import m0,m1,m2,m3,m4,m5,m6,m7,m8"
        self.assertEqual(
            regressions(package(**parts), package(**parts, m8="")),
            ["equivalence.reader imports = 9 (limit 8)"],
        )

    def test_new_cyclic_edges_within_an_existing_cycle(self):
        files = {"a": "from . import b", "b": "from . import c", "c": "from . import a"}
        base = package(**files)
        self.assertEqual(regressions(base, base), [])
        files["c"] += ", b"
        self.assertEqual(
            regressions(base, package(**files)),
            ["New cycle edge equivalence.c -> equivalence.b"],
        )


class Command(unittest.TestCase):
    def test_base_and_untracked_sources_are_read_as_data(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))

        def git(*args):
            return subprocess.check_output(["git", *args], cwd=root, text=True).strip()

        def check(status, *args):
            run = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-P",
                    "-S",
                    "-m",
                    "scripts.module_checks",
                    *args,
                ],
                env=dict(
                    os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1])
                ),
                cwd=root,
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(run.returncode, status, run.stderr + run.stdout)
            return run.stdout

        git("init", "-q")
        package = root / "src/equivalence"
        package.mkdir(parents=True)
        first = package / "first.py"
        first.write_text("raise AssertionError()\n" + "#\n" * 500)
        git("add", ".")
        base = git("write-tree")
        self.assertIn("equivalence.first lines = 501", check(0))
        check(0, "--base", base)
        first.write_text("from . import second")
        second = package / "second.py"
        second.write_text("from . import first")
        self.assertIn("New cycle edge", check(1, "--base", base))
        check(2, "--base", "missing")
        second.write_text("invalid !")
        check(2, "--base", base)
        second.unlink()
        second.symlink_to(first)
        check(2)
        git("add", ".")
        second.unlink()
        check(2, "--base", git("write-tree"))
