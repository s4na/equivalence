"""Exercise the documentation gate in an isolated checkout."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import quote

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/check_readmes.py"


class ReadmeChecks(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.root / "README.md").write_text(
            "[ja](README.ja.md) [Guides](docs/README.md)\n"
        )
        (self.root / "README.ja.md").write_text(
            "[EN](README.md) [使い方](docs/README.ja.md)\n"
        )
        for name in ("demo/README", "docs/api/query"):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.with_suffix(".md").write_text(f"[日本語]({path.name}.ja.md)\n")
            path.with_suffix(".ja.md").write_text(f"[English]({path.name}.md)\n")
        (self.root / "docs/README.md").write_text(
            "[日本語](README.ja.md) [Query](api/query.md)\n"
        )
        (self.root / "docs/README.ja.md").write_text(
            "[English](README.md) [使い方](api/query.ja.md)\n"
        )
        self.guide = self.root / "docs/api/query.md"
        self.other = self.root / "docs/api/query.ja.md"
        (self.root / "PLAN.md").write_text("# Plan\n")
        (self.root / "AGENTS.md").write_text("[Plan](PLAN.md#plan)\n")

    def check(self, expected=None, *args):
        run = subprocess.run(
            [sys.executable, SCRIPT, *args],
            cwd=self.root,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(
            run.returncode, int(expected is not None), run.stderr + run.stdout
        )
        if expected:
            self.assertIn(expected, run.stdout)

    def test_links_and_duplicate_japanese_headings(self):
        title = "## `API` の「使い方」！\n"
        self.other.write_text("[EN](query.md)\n" + title * 2)
        (self.root / "PLAN.md").write_text(
            "# Plan\n[解説](docs/api/query.ja.md#" + quote("api-の使い方-1") + ")\n"
            "~~~md\n[missing](gone)\n## Hidden\n~~~\n"
            "[web](https://example.org/#fake) `[ignore](missing)`\n"
            r"[source](docs/api/test\(1\).txt)"
        )
        self.guide.with_name("test(1).txt").touch()
        self.check()
        self.other.write_text("[EN](query.md)\n" + title)
        self.check("PLAN.md: missing heading")
        (self.root / "PLAN.md").write_text("~~~md\n## Hidden\n~~~\n")
        (self.root / "AGENTS.md").write_text("[Plan](PLAN.md#hidden)")
        self.check("AGENTS.md: missing heading")
        (self.root / "AGENTS.md").write_text("[Plan](PLAN.md)")
        (self.root / "demo/README.md").write_text("[ja](README.ja.md) [old](../old.md)")
        self.check("demo/README.md: missing target")

    def test_indexes_link_to_the_matching_translation(self):
        (self.root / "README.md").write_text("[日本語](README.ja.md)\n")
        self.check("README.md: add a link to docs/README.md")
        (self.root / "docs/README.ja.md").write_text(
            "[English](README.md) [使い方](api/query.md)\n"
        )
        self.check("docs/README.ja.md: add a link to docs/api/query.ja.md")

    def test_translation_and_examples_are_required(self):
        self.other.write_text("```md\n[English](query.md)\n```")
        self.check("language link")
        self.other.write_text("[English](query.md)\n```sh\necho text\n```")
        self.check("examples identical")
        self.guide.unlink()
        self.check("Expected a regular file at docs/api/query.md")

    def test_one_sided_edits_and_paired_deletion(self):
        def git(*args):
            return subprocess.check_output(
                ["git", *args], cwd=self.root, text=True
            ).strip()

        git("init", "-q")
        git("add", ".")
        base = git("write-tree")
        self.guide.write_text("[ja](query.ja.md)\nMore text.\n")
        git("add", ".")
        self.check()
        self.check("Only docs/api/query.md changed", "--base", base)
        self.guide.unlink()
        git("add", ".")
        self.check("Only docs/api/query.md changed", "--base", base)
        self.other.unlink()
        (self.root / "docs/README.md").write_text("[ja](README.ja.md)\n")
        (self.root / "docs/README.ja.md").write_text("[EN](README.md)\n")
        git("add", ".")
        self.check(None, "--base", base)
