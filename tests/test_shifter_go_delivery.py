"""A registered route alone cannot establish that a Go action was generated."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from equivalence.shifter_delivery import native_gaps
from equivalence.shifter_go_delivery import missing_go_handlers

_ROUTES = [
    {
        "method": "GET",
        "path": "/prints",
        "target": "prints#index",
        "path_style": "rails",
    },
    {"method": "GET", "path": "/pages", "target": "pages#show"},
    {"method": "GET", "path": "/notice", "target": "rack:0"},
]

_ACTIONS = """package main
var bindings = map[string]binding{
 "GET /prints": {owner: "PrintsController", action: "index", paths: []string{"format"}},
 "GET /pages": {owner: "PagesController", action: "show"},
 "GET /notice": {status: 200, media: "application/json", text: "[]"},
}
func install(v *vm) {
 v.define("PrintsController", "PaperController")
 v.define("PaperController", "ActionController::API")
 v.define("PagesController", "ActionController::Base")
 v.method("PaperController", "index", false, true, nativeMethod0)
 v.method("PagesController", "show", false, true, nativeMethod1)
}
func nativeMethod0(c *frame, args []any) any {
 return c.invoke("head", []any{204}, nil)
}
func nativeMethod1(c *frame, args []any) any {
 return any(nil)
}
"""

_WEB = """package main
func NewHandler() {
 shifted.Bind(func() {
  entry := bindings[route.Method+" "+route.Path]
  if entry.status != 0 {
   w.WriteHeader(entry.status)
   io.WriteString(w, entry.text)
   return
  }
  v := runtimeFor()
  v.execute(entry)
  w.WriteHeader(v.status)
  io.WriteString(w, v.body)
 })
}
func (v *vm) execute(e binding) { f.process(e.action) }
func (f *frame) process(action string) {
 frame, def := f.lookup(f.self, action)
 def.body(frame, nil)
 frame.implicitHTML()
}
func (v *vm) head(args []any) any { v.status = 204; return true }
func (v *vm) render(args []any) any { v.body = str(args[0]); v.status = 200; return v.body }
"""

_DISPATCH = """package main
func runtimeFor() *vm {
 v := new(vm)
 install(v)
 return v
}
func (v *vm) define(name, base string) { v.parents[name] = base }
func (v *vm) method(owner, name string, static, public bool, fn method) { v.methods[name] = fn }
func (c *frame) lookup(owner, name string) method { return c.v.methods[name] }
func (c *frame) invoke(name string, args []any, block any) any { return c.dispatch(name,args) }
func (c *frame) dispatch(name string, args []any) any {
 v := c.v
 if name == "head" { return v.head(args) }
 return v.render(args)
}
"""

_VIEWS = """package main
var implicitViews = map[string]func(*frame) string{"pages#show": nativeView70616765732373686f77}
func (c *frame) implicitHTML() {
 v := c.v
 render := implicitViews[v.controller+"#"+v.action]
 v.body = render(c)
 v.status = 200
}
func nativeView70616765732373686f77(c *frame) string {
 return "<p>" + nativeView70616765732373686f77_body(c) + "</p>"
}
func nativeView70616765732373686f77_body(c *frame) string {
 var out strings.Builder
 out.WriteString("pages")
 return out.String()
}
"""


class GoDelivery(unittest.TestCase):
    def setUp(self):
        self.app = Path(self.enterContext(TemporaryDirectory()))
        self.actions = self.app / "actions.go"
        self.actions.write_text(_ACTIONS)
        self.web = self.app / "web.go"
        self.web.write_text(_WEB)
        self.dispatch = self.app / "dispatch.go"
        self.dispatch.write_text(_DISPATCH)
        self.views = self.app / "views.go"
        self.views.write_text(_VIEWS)

    def gaps(self):
        return missing_go_handlers(self.app, _ROUTES)

    def test_skipped_class_without_route(self):
        source = Path(self.enterContext(TemporaryDirectory()))
        (source / "app").mkdir()
        (source / "app" / "jobs.rb").write_text(
            "class FoldJob < ActiveJob::Base; def perform; end; end"
        )
        gaps = native_gaps(source, self.app, _ROUTES, to_go=True)
        self.assertEqual(gaps["unresolved_handlers"], [])
        self.assertEqual(
            gaps["declarations"], {"missing_classes": 1, "missing_methods": 1}
        )

    def test_inherited_view_and_static(self):
        self.assertEqual(self.gaps(), [])
        self.actions.write_text(_ACTIONS.replace('"head"', '"render"'))
        self.assertEqual(self.gaps(), [])

    def test_private_shadow(self):
        hidden = 'v.method("PrintsController", "index", false, false, nativeMethod2)'
        code = _ACTIONS.replace(
            "func install(v *vm) {", "func install(v *vm) {\n " + hidden
        )
        self.actions.write_text(
            code
            + _ACTIONS[
                _ACTIONS.index("func nativeMethod0") : _ACTIONS.index(
                    "func nativeMethod1"
                )
            ].replace("nativeMethod0", "nativeMethod2")
        )
        self.assertEqual(self.gaps(), [1])

    def test_override_hides_framework_response(self):
        for base in ("PrintsController", "PaperController"):
            for method in ("render", "head"):
                with self.subTest(base=base, method=method):
                    shadow = (
                        f'v.method("{base}", "{method}", false, false, nativeMethod2)'
                    )
                    code = _ACTIONS.replace('"head"', f'"{method}"').replace(
                        "func install(v *vm) {", "func install(v *vm) {\n " + shadow
                    )
                    self.actions.write_text(
                        code
                        + "func nativeMethod2(c *frame, args []any) any { return nil }"
                    )
                    self.assertEqual(self.gaps(), [1])

    def test_delegated_reply(self):
        reply = 'return c.invoke("head", []any{204}, nil)'
        call = 'return c.invoke("finish", nil, nil)'
        registered = (
            'v.method("PrintsController", "finish", false, false, nativeMethod2)'
        )
        delegated = _ACTIONS.replace(reply, f"if !ok {{ {reply} }}; {call}").replace(
            "func install(v *vm) {", "func install(v *vm) {\n " + registered
        )
        helper = "func nativeMethod2(c *frame, args []any) any { " + reply + " }"
        self.actions.write_text(delegated + helper)
        self.assertEqual(self.gaps(), [])
        for broken in [
            delegated,
            delegated + helper.replace(reply, call),
            delegated + helper.replace(reply, 'return c.invoke("index", nil, nil)'),
            delegated + helper.replace(reply, "return nil"),
            delegated.replace(registered, "") + helper,
        ]:
            with self.subTest(change=broken[-60:]):
                self.actions.write_text(broken)
                self.assertEqual(self.gaps(), [1])

    def test_explicit_self_requires_dispatch(self):
        reply = 'return c.invoke("head", []any{204}, nil)'
        delegate = 'return c.invokeSelf("finish", nil, nil)'
        program = _ACTIONS.replace(reply, delegate).replace(
            "func install(v *vm) {",
            'func install(v *vm) {\n v.method("PaperController", "finish", false, false, nativeMethod2)',
        )
        helper = "func nativeMethod2(c *frame, args []any) any { " + reply + " }"
        runtime = (
            _DISPATCH.replace(
                "c.dispatch(name,args)",
                "c.dispatch(c.self, name, args, block, implicitReceiver)",
            ).replace(
                "dispatch(name string, args []any)",
                "dispatch(recv any, name string, args []any, b block, mode callMode)",
            )
            + """
func (c *frame) invokeSelf(name string, args []any, b block) any {
 return c.dispatch(c.self, name, args, b, allowPrivate)
}
"""
        )
        self.actions.write_text(program + helper)
        for changed in (
            _DISPATCH,
            runtime.replace("allowPrivate", "implicitReceiver"),
            runtime.replace("c.self,", "nil,"),
        ):
            self.dispatch.write_text(changed)
            self.assertEqual(self.gaps(), [1])
        self.dispatch.write_text(runtime)
        self.assertEqual(self.gaps(), [])
        override = (program + helper).replace(
            "func install(v *vm) {",
            'func install(v *vm) {\n v.method("PrintsController", "finish", false, false, nativeMethod3)',
        )
        for guard, gaps in (
            ("checkArity(args, 0, 1)", []),
            ("checkArity(args, 1, 1)", [1]),
            ('args, keywords := splitKeywords(args, []string{"id"}, []string{})', [1]),
        ):
            child = helper.replace("nativeMethod2", "nativeMethod3").replace(
                reply, guard + "; " + reply
            )
            self.actions.write_text(override + "\n" + child)
            self.assertEqual(self.gaps(), gaps)
        self.actions.write_text(program)
        self.assertEqual(self.gaps(), [1])
        self.actions.write_text(_ACTIONS.replace("c.invoke(", "c.invokeSelf("))
        self.assertEqual(self.gaps(), [1])

    def test_uninstalled_program(self):
        self.dispatch.write_text(_DISPATCH.replace("install(v)", "// install(v)"))
        self.assertEqual(self.gaps(), [1, 2, 3])

    def test_action_omissions(self):
        for old, new in [
            ('"GET /prints"', '"POST /prints"'),
            ('paths: []string{"format"}', "paths: []string{}"),
            ('owner: "PrintsController"', 'owner: "PaperController"'),
            ('action: "index"', 'action: "no_index"'),
            ('"ActionController::API"', '"PrintsController"'),
            ('v.define("PaperController"', '// v.define("PaperController"'),
            ('v.method("PaperController"', '// v.method("PaperController"'),
            ("false, true, nativeMethod0", "true, true, nativeMethod0"),
            ("func nativeMethod0", "func orphan"),
            ('return c.invoke("head", []any{204}, nil)', "return nil"),
            (
                'return c.invoke("head", []any{204}, nil)',
                'return func(){ c.invoke("head", []any{204}, nil) }',
            ),
            ('"head", []any{204}', '"head", nil'),
        ]:
            with self.subTest(change=old):
                self.actions.write_text(_ACTIONS.replace(old, new))
                self.assertEqual(self.gaps(), [1])

    def test_view_omissions(self):
        for old, new in [
            ('"pages#show"', '"prints#index"'),
            ("func nativeView", "func lost"),
            ("return out.String()", 'return ""'),
            ('out.WriteString("pages")', ""),
            ("render(c)", '""'),
            ("v.body = render(c)", "render(c)"),
        ]:
            with self.subTest(change=old):
                self.views.write_text(_VIEWS.replace(old, new))
                self.assertEqual(self.gaps(), [2])
        self.views.unlink()
        self.assertEqual(self.gaps(), [2])

    def test_static_reply_requires_data(self):
        for old, new in [
            ("status: 200", "status: 204"),
            (', text: "[]"', ""),
            ('media: "application/json"', "media: contentType()"),
        ]:
            with self.subTest(change=old):
                self.actions.write_text(_ACTIONS.replace(old, new))
                self.assertEqual(self.gaps(), [3])

    def test_ambiguity_and_invalid_go(self):
        for suffix in [
            "func nativeMethod0(c *frame, args []any) any {return nil}",
            "func broken(",
            "var bindings = map[string]binding{}",
        ]:
            with self.subTest(suffix=suffix):
                self.actions.write_text(_ACTIONS + suffix)
                self.assertEqual(self.gaps(), [1, 2, 3])
        self.actions.unlink()
        self.assertEqual(self.gaps(), [1, 2, 3])

    def test_static_reply_only(self):
        self.actions.write_text("""package main
var bindings = map[string]binding{
 "GET /notice": {status: 200, media: "application/json", text: "[]"},
}
func install(v *vm) {}
""")
        self.assertEqual(self.gaps(), [1, 2])
        self.web.write_text(_WEB.replace("io.WriteString(w, entry.text)", ""))
        self.assertEqual(self.gaps(), [1, 2, 3])

    def test_partial_reply(self):
        reply = 'return c.invoke("head", []any{204}, nil)'
        branch = f"if ok {{ {reply} }} else {{ return nil }}"
        self.actions.write_text(_ACTIONS.replace(reply, branch))
        self.assertEqual(self.gaps(), [1])
        self.actions.write_text(
            _ACTIONS.replace(reply, "if ok { return nil }; " + reply)
        )
        self.assertEqual(self.gaps(), [1])
        self.actions.write_text(
            _ACTIONS.replace(reply, branch.replace("return nil", reply))
        )
        self.assertEqual(self.gaps(), [])

    def test_disconnected_runtime(self):
        self.web.write_text(_WEB.replace("v.status = 204; ", ""))
        self.assertEqual(self.gaps(), [1])
        self.web.write_text(_WEB.replace("def.body(frame, nil)", ""))
        self.assertEqual(self.gaps(), [1, 2, 3])
        self.web.write_text(_WEB.replace('route.Method+" "+route.Path', "route.Path"))
        self.assertEqual(self.gaps(), [1, 2, 3])
        self.web.unlink()
        self.assertEqual(self.gaps(), [1, 2, 3])
