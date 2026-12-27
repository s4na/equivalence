"""Protect all input directories before starting a trusted tool."""

import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from equivalence.model import Unsupported
from equivalence.shifter_snapshot import snapshots


class SourceCopies(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.app = root / "app"
        self.source = root / "source"
        self.interpreter = root / "ruby"
        self.app.mkdir()
        self.source.mkdir()
        self.tool = Path(sys.executable).resolve()

    def test_source_and_output_are_separate_disposable_copies(self):
        (self.source / "entry.rb").write_text("original")
        with snapshots([self.app], self.tool, source=self.source) as inputs:
            self.assertNotEqual(inputs.apps[0], self.app)
            self.assertEqual((inputs.source / "entry.rb").read_text(), "original")
            (inputs.source / "entry.rb").write_text("edited")
        self.assertEqual((self.source / "entry.rb").read_text(), "original")
        self.assertFalse(inputs.apps[0].exists())
        self.assertFalse(inputs.source.exists())

    def test_interpreter_hardlinks_are_rejected_in_either_tree(self):
        self.interpreter.write_text("must not run")
        self.interpreter.chmod(0o700)
        for directory in (self.app, self.source):
            link = directory / "linked"
            link.hardlink_to(self.interpreter)
            with (
                self.assertRaises(Unsupported),
                snapshots(
                    [self.app], self.tool, source=self.source, ruby=self.interpreter
                ),
            ):
                self.fail("unexpected untrusted input")
            link.unlink()

    def test_ambiguous_sources_are_rejected(self):
        for roots in ([self.source], [self.app, self.app]):
            with (
                self.assertRaises(Unsupported),
                snapshots(roots, self.tool, source=self.source),
            ):
                self.fail("expected one output and one distinct source")
