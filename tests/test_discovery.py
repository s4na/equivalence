"""Literal registrations can precede definitions in a different source file."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from equivalence.discovery import discover
from equivalence.syntax import text


class Discovery(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()

    def test_later_controller_and_class_methods_keep_their_locations(self):
        (self.root / "config").mkdir()
        (self.root / "config/routes.rb").write_text("""
            Rails.application.routes.draw do
              get "/items/:id", to: "items#show"
            end
        """)
        methods = self.root / "handlers.rb"
        methods.write_text("""class ItemsController
  def show; Reader.value; end
end
class Reader
  def self.value; 1; end
end
""")
        [endpoint] = discover(self.root)["GET /items/:"]
        self.assertTrue(endpoint.active)
        [action] = endpoint.functions[endpoint.handler]
        [helper] = endpoint.functions["Reader.value"]
        self.assertEqual(endpoint.locations[action], [str(methods), 2])
        self.assertEqual(endpoint.locations[helper], [str(methods), 5])

    def test_go_handlers_stay_in_their_directory_without_a_module(self):
        for name in ("a", "b"):
            folder = self.root / name
            folder.mkdir()
            (folder / "main.go").write_text(
                'package main\nfunc main() { http.HandleFunc("GET /'
                + name
                + '", read) }'
            )
            (folder / "read.go").write_text(
                'package main\nfunc read() string { return "' + name + '" }'
            )
            (folder / "read_test.go").write_text("invalid source")
        routes = discover(self.root)
        for name in ("a", "b"):
            [endpoint] = routes["GET /" + name]
            self.assertTrue(endpoint.active)
            [handler] = endpoint.functions[endpoint.handler]
            self.assertIn('"' + name + '"', text(handler))
