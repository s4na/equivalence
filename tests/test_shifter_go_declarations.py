"""Check the entry package independently of ServeMux and HTTP evidence."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from equivalence.shifter_go_declarations import declaration_gaps


class GoDeclarations(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(TemporaryDirectory()))
        self.source = base / "source"
        self.app = base / "app"
        self.source.mkdir()
        self.entry = self.source / "entry.go"
        self.entry.write_text("package sample\nfunc routes() {}\n")
        self.actions = self.app / "lib/actions.rb"
        self.actions.parent.mkdir(parents=True)
        self.register()

    def register(self, extra=""):
        self.actions.write_text(
            f"""class ShiftedProgram
  def initialize_types
    @globals = {{}}
    register("", "routes", ->() {{ nil }})
    {extra}
  end
end
"""
        )

    def check(self, functions=0, methods=0):
        self.assertEqual(
            declaration_gaps(self.source, self.app),
            {"missing_functions": functions, "missing_methods": methods},
        )

    def test_unused_functions_and_methods_in_other_files(self):
        (self.source / "extra.go").write_text(
            """package sample
type Meter struct{}
type Gauge struct{}
func reset() {}
func (m *Meter) reset() {}
func (Gauge) reset() {}
func (m Meter) pause() {}
"""
        )
        self.register(
            """register("Meter", "reset", ->(m) { nil })
    register("", "pause", ->() { nil })
    register("", "@helper1", ->() { return 1 })"""
        )
        self.check(functions=1, methods=2)
        self.register(
            """register("Meter", "pause", ->(m) { nil })
    register("Meter", "reset", ->(m) { nil })
    register("Gauge", "reset", ->(g) { nil })
    register("", "reset", ->() { nil })"""
        )
        self.check()

    def test_only_direct_registrations_count(self):
        self.entry.write_text("package sample\nfunc routes() {}\nfunc hidden() {}\n")
        self.register('register("", "other", ->() { register("", "hidden", ->() {}) })')
        self.check(functions=1)
        self.register('register("", "hidden", -> { _1 })')
        self.check(functions=1)
        self.register('register("", "hidden", ->() { nil })')
        self.check()

    def test_only_entry_declarations_count(self):
        for name in ("entry_test.go", "_testdata.go", ".hidden.go", "extra.txt"):
            (self.source / name).write_text("invalid source")
        nested = self.source / "nested"
        nested.mkdir()
        (nested / "app.go").write_text("package other\nfunc helper() {}")
        (self.source / "linux.go").write_text(
            """package sample
// func comment() {}
var makeValue = func() int { return 1 }
type Handler interface { run() }
type Server struct{}
func (s (*Server)) run() {}
"""
        )
        self.register('register("Server", "run", ->(s) { nil })')
        self.check()

    def test_callback_shape(self):
        self.entry.write_text(
            "package sample\nfunc routes() {}\nfunc (*Meter) add(a, b int, rest ...int) {}"
        )
        for params, body in (
            ("m,a,b,*rest", "nil"),
            ("m,a,b,*rest", ""),
            ("m,a,b,rest", "nil"),
            ("m,a,*rest", "nil"),
        ):
            with self.subTest(params=params, body=body):
                self.register(f'register("Meter", "add", ->({params}) {{ {body} }})')
                self.check(methods=int(not body or params != "m,a,b,*rest"))

    def test_ambiguous_source_is_unavailable(self):
        for source in (
            "package sample\nfunc routes() {}",
            "package sample\nfunc (T) run() {}\nfunc (*T) run() {}",
            "package sample\nfunc (x, y T) run() {}",
            "package sample\nfunc (T[A]) run() {}",
            "package other\nfunc work() {}",
            "package sample\nfunc external()",
            "package sample\nfunc broken(",
            "//go:build custom\n\npackage sample\nfunc work() {}",
            "// +build custom\n\npackage sample\nfunc work() {}",
        ):
            with self.subTest(source=source):
                (self.source / "extra.go").write_text(source)
                self.assertEqual(
                    declaration_gaps(self.source, self.app), {"unavailable": True}
                )

    def test_platform_selection_is_unavailable(self):
        (self.source / "extra_linux_amd64.go").write_text("package sample")
        self.assertEqual(declaration_gaps(self.source, self.app), {"unavailable": True})

    def test_unreadable_or_ambiguous_registrations_are_unavailable(self):
        for extra in (
            'register("", "routes", ->() {})',
            'register("", dynamic, ->() {})',
            'register("", "other", nil)',
            'register("", "other")',
            "end\n  def initialize_types",
            "broken(",
        ):
            with self.subTest(extra=extra):
                self.register(extra)
                self.assertEqual(
                    declaration_gaps(self.source, self.app), {"unavailable": True}
                )
        self.actions.unlink()
        self.assertEqual(declaration_gaps(self.source, self.app), {"unavailable": True})
