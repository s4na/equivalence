"""Explicit Rails declarations can be omitted even when every route is served."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from equivalence.shifter_ruby_declarations import declaration_gaps

_ACTIONS = """package main
func install(v *vm) {
 v.define("Box::Tag", "")
 v.method("Box::Tag", "code", false, false, nativeMethod0)
 v.method("Box::Tag", "code", true, true, nativeMethod1)
}
func nativeMethod0(c *frame, args []any) any { return nil }
func nativeMethod1(c *frame, args []any) any { return nil }
"""


class RubyDeclarations(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(TemporaryDirectory()))
        self.source = base / "input"
        self.app = base / "output"
        self.source.mkdir()
        self.app.mkdir()
        self.actions = self.app / "actions.go"
        self.actions.write_text(_ACTIONS)

    def write(self, name, body):
        path = self.source / "app" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)

    def check(self, classes=0, methods=0):
        self.assertEqual(
            declaration_gaps(self.source, self.app),
            {"missing_classes": classes, "missing_methods": methods},
        )

    def unavailable(self):
        self.assertEqual(declaration_gaps(self.source, self.app), {"unavailable": True})

    def test_routes_only(self):
        (self.source / "outside.rb").write_text("class Unrelated; end")
        self.check()
        self.write("note.txt", "class Skipped; end")
        self.write("note.rb", '# class Ignored\n"def missing; end"')
        self.check()

    def test_omitted_jobs_and_mailers(self):
        self.write("jobs/base.rb", "class Work < ActiveJob::Base; end")
        self.write(
            "other/nested/work.rb",
            "module Box; class Task < Work; queue_as :low; def perform; end; end; end",
        )
        self.write(
            "mailers/notice.rb",
            "module Box; class Notice < ActionMailer::Base; def deliver; end; end; end",
        )
        self.write("tag.rb", "class Box::Tag; def code; end; end")
        self.check(classes=3, methods=2)

    def test_owner_and_receiver(self):
        self.write(
            "tag.rb",
            "module Box; class Tag; private; def code; end; def self.code = 1; end; end",
        )
        self.check()
        self.actions.write_text(_ACTIONS.replace('"code", true', '"unused", true'))
        self.check(methods=1)
        self.actions.write_text(
            _ACTIONS.replace('"Box::Tag", "code", false', '"Tag", "code", false')
        )
        self.check(methods=1)
        self.actions.write_text(_ACTIONS.replace('v.define("Box::Tag", "")', ""))
        self.check(classes=1)
        self.actions.write_text(_ACTIONS.replace('""', '"Module"'))
        self.check(classes=1)

    def test_attributes(self):
        self.write(
            "tag.rb",
            """class Box::Tag
  attr_reader :code, "label"
  attr_writer :'color'
  attr_accessor :size
end""",
        )
        self.check(methods=4)
        self.actions.write_text(_ACTIONS.replace('"code", true', '"size=", false'))
        self.check(methods=3)

    def test_registration_requires_a_body(self):
        self.write("tag.rb", "class Box::Tag; def self.code = 1; end")
        for before, after in (
            ("func nativeMethod1", "func unrelated"),
            ("nativeMethod1(c *frame, args []any)", "nativeMethod1()"),
            ("return nil", "/* omitted */"),
            ("return nil", ";"),
        ):
            with self.subTest(after=after):
                self.actions.write_text(_ACTIONS.replace(before, after))
                self.check(methods=1)

    def test_ambiguous_or_dynamic_declarations(self):
        for example in (
            "class Broken",
            "class Box::Tag; end; class Box::Tag; end",
            "class Tag; def code; end; attr_reader :code; end",
            "class Tag; def other.code; end; end",
            "class Tag; attr_reader variable; end",
            "class Tag; attr_reader; end",
            "class Tag; define_method(:code) { 1 }; end",
            "class Tag; send(:define_method, :code) { 1 }; end",
            "class Tag; class << self; def code; end; end; end",
            "class Tag; def outer; def inner; end; end; end",
            "if enabled; class Hidden; end; end",
            "Tag = Class.new",
            "module Codes; module_function; def code; end; end",
            "module Codes; module_function if enabled; def code; end; end",
            "module Codes; extend ActiveSupport::Concern; def code; end; end",
        ):
            with self.subTest(example=example):
                self.write("ambiguous.rb", example)
                self.unavailable()

    def test_invalid_or_ambiguous_registrations(self):
        for source in (
            "package main",
            "package main\nfunc install(",
            _ACTIONS.replace('"code", true, true', '"code", false, true'),
            _ACTIONS.replace("nativeMethod1", "nativeMethod0"),
        ):
            with self.subTest(source=source):
                self.actions.write_text(source)
                self.unavailable()
        self.actions.unlink()
        self.unavailable()

    def test_invalid_encoding(self):
        self.actions.write_bytes(_ACTIONS.encode() + b"//\xff")
        self.unavailable()
        self.actions.write_text(_ACTIONS)
        self.write("tag.rb", "class Box::Tag; end")
        (self.source / "app" / "tag.rb").write_bytes(b"# \xff")
        self.unavailable()
