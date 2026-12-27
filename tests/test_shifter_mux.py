"""Registration on the wrong object must not cover the expected handler."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from test_shifter_rails_delivery import native_rails_fixture

from equivalence.shifter_rails_delivery import missing_rails_handlers

_ROUTE = {"method": "GET", "path": "/private", "target": "serve"}
_CREATE = 'm = invoke("http", "NewServeMux")'
_REGISTER = 'call(m, "HandleFunc", "GET /private", global("serve"))'


class MuxBinding(unittest.TestCase):
    def setUp(self):
        self.app = Path(self.enterContext(TemporaryDirectory()))
        native_rails_fixture(self.app)
        self.code = self.app / "lib/actions.rb"
        self.source = self.code.read_text()
        self.assertIn(_CREATE, self.source)
        self.assertIn(_REGISTER, self.source)

    def check(self, body, missing):
        self.code.write_text(body)
        self.assertEqual(missing_rails_handlers(self.app, [_ROUTE]), missing)

    def test_lost_mux(self):
        for before, after in [
            (_CREATE, ""),
            (_CREATE, 'm = invoke("http", "Other")'),
            (_REGISTER, _REGISTER.replace("(m,", "(other,")),
            (_REGISTER, "m = nil; " + _REGISTER),
            ("return m", "return unused"),
            ("return m", 'return invoke("http", "NewServeMux")'),
            ("return m", 'm = invoke("http", "NewServeMux"); return m'),
            (_REGISTER, _REGISTER.replace("call(m,", 'invoke("http",')),
        ]:
            with self.subTest(replacement=after):
                self.check(self.source.replace(before, after), [1])

    def test_default_mux_then_fresh_mux(self):
        initial = _REGISTER.replace("call(m,", 'invoke("http",')
        body = self.source.replace(_REGISTER, "").replace(
            _CREATE, initial + "; " + _CREATE
        )
        self.check(body, [1])

    def test_alias_and_helper(self):
        source = self.source.replace(_REGISTER, 'copy = m; invoke("", "add", copy)')
        helper = (
            'register("", "add", ->(target) { '
            + _REGISTER.replace("(m,", "(target,")
            + "; nil })"
        )
        source = source.replace(
            'register("", "serve"', helper + '\n    register("", "serve"'
        )
        self.check(source, [])
        self.check(source.replace("copy = m", "copy = other"), [1])
        self.check(source.replace("call(target,", "call(m,"), [1])

    def test_receiver_field(self):
        source = self.source.replace(
            _CREATE,
            'm = new_reference("Board", literal("Board", [["mux", invoke("http", "NewServeMux")]]))',
        )
        source = source.replace("call(m,", 'call(get(m, "mux"),').replace(
            "return m", 'return get(m, "mux")'
        )
        self.check(source, [])
        self.check(source.replace('get(m, "mux")', 'get(m, "other")', 1), [1])
