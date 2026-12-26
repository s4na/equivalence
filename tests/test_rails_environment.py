"""Verify application bundle selection without booting Rails."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from equivalence.execute import rails_environment


class RailsEnvironment(unittest.TestCase):
    def test_bundle_and_lockfile_are_selected_independently(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve() / "app"
            root.mkdir()
            (root / "Gemfile").touch()
            variant = root / "alternate.gemfile"
            variant.touch()
            foreign = root.parent / "Gemfile.lock"
            config = {"BUNDLE_GEMFILE": str(variant), "BUNDLE_LOCKFILE": str(foreign)}
            with patch.dict(os.environ, config, clear=True):
                env = rails_environment(root)
                self.assertEqual(env["BUNDLE_GEMFILE"], str(variant))
                self.assertNotIn("BUNDLE_LOCKFILE", env)
                self.assertEqual(os.environ.copy(), config)
                os.environ["BUNDLE_LOCKFILE"] = str(variant) + ".lock"
                self.assertEqual(
                    rails_environment(root)["BUNDLE_LOCKFILE"], str(variant) + ".lock"
                )

    def test_custom_command_and_apps_without_a_gemfile_keep_caller_bundle(self):
        config = {"BUNDLE_GEMFILE": "other.gemfile", "BUNDLE_LOCKFILE": "other.lock"}
        expected = {**config, "RAILS_ENV": "test", "RACK_ENV": "test"}
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.dict(os.environ, config, clear=True),
        ):
            root = Path(directory)
            self.assertEqual(rails_environment(root), expected)
            (root / "Gemfile").touch()
            self.assertEqual(rails_environment(root, custom=True), expected)
