"""Synthetic source shapes for the generated Rails dispatch chain."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from equivalence.shifter_rails_delivery import missing_rails_handlers


def native_rails_fixture(app):
    """Write a small, statically linked Rails action for one synthetic GET."""
    sources = {
        "config/application.rb": """require_relative '../lib/program'
module ShiftedAPI
  class Application < Rails::Application
    config.x.shifted_resolver = lambda do |route|
      ->(env) { ShiftedProgram.new.serve(route, env) }
    end
  end
end
""",
        "config/routes.rb": """Rails.application.routes.draw do
  resolve_route = Rails.application.config.x.shifted_resolver
  bind = lambda do |method, path, target, file, line|
    route = { "method" => method, "path" => path, "target" => target }
    resolve_route.call(route.freeze)
  end
  get "/private", to: bind.call("GET", "/private", "serve", "main.go", 5), format: false
end
""",
        "lib/program.rb": """require_relative 'dispatch.rb'
require_relative 'functions.rb'
require_relative 'http.rb'
require_relative 'actions.rb'
require_relative 'rack.rb'
class ShiftedProgram
  FACTORY = ["", "routes"].freeze
  REGISTRATIONS = [["GET", "/private"]].freeze
end
""",
        "lib/dispatch.rb": """class ShiftedProgram
  def initialize
    @methods = {}
    initialize_types
  end
  def register(owner, name, fn)
    @methods[[owner, name]] = fn
  end
  def global(name)
    @methods.fetch(["", name])
  end
  def method_value(owner, value, name)
    ->(*args) { typed_call(owner, value, name, *args) }
  end
  def typed_call(owner, value, name, *args)
    @methods.fetch([owner, name]).call(value, *args)
  end
  def call(obj, name, *args)
    case obj
    when Mux, Response then web_call(obj, name, args)
    end
  end
end
""",
        "lib/functions.rb": """class ShiftedProgram
  def invoke(pkg, name, *args)
    case pkg
    when "" then builtin(name, args)
    when "http" then http_function(name, args)
    end
  end
  def builtin(name, args)
    global(name).call(*args)
  end
end
""",
        "lib/http.rb": """class ShiftedProgram
  Mux = Class.new(Hash)
  Response = Struct.new(:status, :body)
  def http_function(name, args)
    case name
    when "NewServeMux" then Mux.new
    when "Handle", "HandleFunc" then bind_route(@default_mux, *args)
    end
  end
  def web_call(obj, name, args)
    case obj
    when Mux
      bind_route(obj, *args) if %w[HandleFunc Handle].include?(name)
    when Response
      write_status(obj, args.first) if name == "WriteHeader"
      write_body(obj, args.first) if name == "Write"
    end
  end
  def write_status(res, code)
    res.status = code
  end
  def write_body(res, data)
    write_status(res, 200) unless res.status
    res.body.write(data)
  end
end
""",
        "lib/rack.rb": """require "stringio"
class ShiftedProgram
  def bind_route(mux, pattern, fn)
    mux[pattern.split] = fn
  end
  def serve(route, env)
    mux = build_mux
    fn = mux.fetch(route.values_at("method", "path"))
    res = Response.new(nil, StringIO.new)
    fn.call(res, env)
    [res.status, {}, [res.body.string]]
  end
  def build_mux
    owner, name = FACTORY
    invoke("", name)
  end
end
""",
        "lib/actions.rb": """class ShiftedProgram
  def initialize_types
    register("", "routes", ->() {
      m = invoke("http", "NewServeMux")
      call(m, "HandleFunc", "GET /private", global("serve"))
      return m
      nil
    })
    register("", "serve", ->(w, r) {
      call(w, "WriteHeader", 204)
      nil
    })
  end
end
""",
    }
    for name, source in sources.items():
        path = app / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(source)


class RailsDelivery(unittest.TestCase):
    def setUp(self):
        self.app = Path(self.enterContext(TemporaryDirectory()))
        native_rails_fixture(self.app)
        self.routes = [{"method": "GET", "path": "/private", "target": "serve"}]

    def edit(self, name, old, new):
        path = self.app / name
        data = path.read_text()
        self.assertEqual(data.count(old), 1)
        path.write_text(data.replace(old, new))

    def missing(self):
        return missing_rails_handlers(self.app, self.routes)

    def test_linked_route(self):
        self.assertEqual(self.missing(), [])

    def test_missing_http_dependency(self):
        for name in ("functions.rb", "http.rb"):
            with self.subTest(name=name):
                native_rails_fixture(self.app)
                self.edit("lib/program.rb", f"require_relative '{name}'", "")
                self.assertEqual(self.missing(), [1])
                native_rails_fixture(self.app)
                (self.app / "lib" / name).unlink()
                self.assertEqual(self.missing(), [1])

    def test_missing_runtime_link(self):
        for name, before, after in (
            ("dispatch", "def global(", "def alternate("),
            ("dispatch", "def call(", "def alternate("),
            ("dispatch", "web_call(obj, name, args)", "nil"),
            ("dispatch", '@methods.fetch(["", name])', "nil"),
            ("functions", "def invoke(", "def alternate("),
            ("functions", "then http_function(name, args)", "then nil"),
            ("functions", "global(name).call(*args)", "nil"),
            ("http", "def web_call(", "def alternate("),
            ("http", "bind_route(obj, *args)", "nil"),
            ("http", "bind_route(@default_mux, *args)", "nil"),
            ("http", "write_status(obj, args.first)", "nil"),
            ("http", "write_body(obj, args.first)", "nil"),
            ("http", "res.status = code", "nil"),
            ("http", "res.body.write(data)", "nil"),
            ("rack", "mux[pattern.split] = fn", "nil"),
            ("rack", "fn.call(res, env)", "fn.call(env, env)"),
            ("rack", "fn.call(res, env)", "fn.call(res)"),
            ("rack", "[res.body.string]", "[]"),
        ):
            with self.subTest(name=name, before=before):
                native_rails_fixture(self.app)
                self.edit(f"lib/{name}.rb", before, after)
                self.assertEqual(self.missing(), [1])

    def test_missing_named_handler(self):
        self.edit("lib/actions.rb", 'register("", "serve"', 'register("", "other"')
        self.assertEqual(self.missing(), [1])

    def test_wrong_binding(self):
        self.edit("config/routes.rb", '"serve"', '"other"')
        self.assertEqual(self.missing(), [1])

    def test_wrong_target(self):
        self.edit("lib/actions.rb", 'global("serve")', 'global("other")')
        self.edit("lib/actions.rb", 'register("", "serve"', 'register("", "other"')
        self.assertEqual(self.missing(), [1])

    def test_wrong_writer(self):
        for replacement in (
            'call(r, "WriteHeader", 204)',
            'call(other, "Write", "text")',
            'w = r; call(w, "WriteHeader", 204)',
            'invoke("io", "WriteString", r, "text")',
            'invoke("http", "NotFound", w, w)',
            'call(invoke("json", "NewEncoder", r), "Encode", 123)',
        ):
            with self.subTest(replacement=replacement):
                native_rails_fixture(self.app)
                self.edit("lib/actions.rb", 'call(w, "WriteHeader", 204)', replacement)
                self.assertEqual(self.missing(), [1])

    def test_wrong_arity(self):
        for replacement in (
            'invoke("io", "WriteString", w)',
            'invoke("http", "Error", w, "x")',
            'invoke("fmt", "Fprintf", w)',
            'call(w, "WriteHeader", 204, 205)',
            'call(w, "Write")',
            'call(invoke("json", "NewEncoder", w), "Encode")',
        ):
            with self.subTest(replacement=replacement):
                native_rails_fixture(self.app)
                self.edit("lib/actions.rb", 'call(w, "WriteHeader", 204)', replacement)
                self.assertEqual(self.missing(), [1])

    def test_writer_aliases(self):
        for replacement in (
            'out = w; call(out, "WriteHeader", 200)',
            'out = invoke("json", "NewEncoder", w); call(out, "Encode", 123)',
            'invoke("io", "WriteString", w, "text")',
            'invoke("http", "NotFound", w, r)',
        ):
            with self.subTest(replacement=replacement):
                native_rails_fixture(self.app)
                self.edit("lib/actions.rb", 'call(w, "WriteHeader", 204)', replacement)
                self.assertEqual(self.missing(), [])

    def redirect(self):
        native_rails_fixture(self.app)
        self.edit(
            "lib/actions.rb",
            'call(w, "WriteHeader", 204)',
            'invoke("http", "Redirect", w, r, "/ink", 302)',
        )
        self.edit(
            "lib/http.rb",
            '    when "NewServeMux"',
            '    when "Redirect" then redirect(*args)\n    when "NewServeMux"',
        )
        self.edit(
            "lib/http.rb",
            "  def web_call",
            """  def redirect_url(request, target)
    target
  end
  def redirect(res, request, target, status)
    url = redirect_url(request, target)
    headers = call(res, "Header")
    location = url.b.gsub(" ", "%20")
    header_call(headers, "Set", ["Location", location])
    call(res, "WriteHeader", status)
  end
  def header_call(headers, name, args)
    key, value = args
    case name
    when "Set"
      (headers[key] ||= []) << value
    end
  end
  def web_call""",
        )
        self.edit(
            "lib/http.rb",
            "Struct.new(:status, :body)",
            "Struct.new(:status, :body, :headers)",
        )
        self.edit(
            "lib/http.rb",
            "    when Response",
            '    when Response\n      return obj.headers if name == "Header"',
        )
        self.edit("lib/rack.rb", "StringIO.new)", "StringIO.new, {})")
        self.edit(
            "lib/rack.rb",
            "[res.status, {},",
            "headers = res.headers\n    [res.status, headers,",
        )

    def test_redirect_arguments(self):
        self.redirect()
        self.assertEqual(self.missing(), [])
        for args in (
            'r, r, "/ink", 302',
            'w, w, "/ink", 302',
            'w, r, "/ink"',
            'w, r, "/ink", 302, nil',
        ):
            with self.subTest(args=args):
                self.redirect()
                self.edit("lib/actions.rb", 'w, r, "/ink", 302', args)
                self.assertEqual(self.missing(), [1])

    def test_redirect_uses_the_committed_headers(self):
        commit = "res.sent = res.headers.transform_values(&:dup)"
        snapshot = (
            "headers = (res.sent || res.headers).transform_keys(&:downcase)"
            ".transform_values { |vs| vs.one? ? vs.first : vs }"
        )
        for name, before, after in (
            ("http", commit, "res.sent = {}"),
            ("http", commit, "nil"),
            ("http", commit, commit + "\n    res.sent = {}"),
            ("rack", "res.sent || res.headers", "{} || res.headers"),
            (
                "rack",
                "fn.call(res, env)\n    " + snapshot,
                snapshot + "\n    fn.call(res, env)",
            ),
        ):
            with self.subTest(name=name, after=after):
                self.redirect()
                self.edit("lib/http.rb", ":body, :headers)", ":body, :headers, :sent)")
                self.edit(
                    "lib/http.rb",
                    "res.status = code",
                    "res.status = code\n    " + commit,
                )
                self.edit("lib/rack.rb", "headers = res.headers", snapshot)
                self.assertEqual(self.missing(), [])
                self.edit(f"lib/{name}.rb", before, after)
                self.assertEqual(self.missing(), [1])

    def test_redirect_runtime(self):
        for name, before, after in (
            ("http", "redirect(*args)", "nil"),
            ("http", "redirect(*args)", "redirect(*other)"),
            ("http", "def redirect(", "def unused("),
            ("http", "def redirect(res, request", "def redirect(request, res"),
            ("http", "def redirect_url(request, target)", "def redirect_url(target)"),
            ("http", "def header_call(headers, name", "def header_call(name, headers"),
            ("http", "def redirect_url(", "def unused("),
            ("http", "    target\n", "    nil\n"),
            (
                "http",
                "    location =",
                '    call(res, "WriteHeader", status)\n    location =',
            ),
            (
                "http",
                "redirect_url(request, target)\n    headers",
                "redirect_url(target, request)\n    headers",
            ),
            ("http", 'call(res, "Header")', 'call(other, "Header")'),
            ("http", "url.b.gsub", "other.b.gsub"),
            ("http", '["Location", location]', '["Location", other]'),
            ("http", 'header_call(headers, "Set", ["Location", location])', "nil"),
            (
                "http",
                'call(res, "WriteHeader", status)',
                'call(res, "WriteHeader", 200)',
            ),
            (
                "http",
                'call(res, "WriteHeader", status)',
                'unused = ->() { call(res, "WriteHeader", status) }',
            ),
            (
                "http",
                'call(res, "WriteHeader", status)',
                'return; call(res, "WriteHeader", status)',
            ),
            ("http", "return obj.headers", "return {}"),
            ("http", "def header_call(", "def unused("),
            ("http", "(headers[key] ||= []) << value", "nil"),
            ("rack", "headers = res.headers", "headers = {}"),
            ("rack", "res.status, headers,", "res.status, {},"),
        ):
            with self.subTest(name=name, before=before, after=after):
                self.redirect()
                self.edit(f"lib/{name}.rb", before, after)
                self.assertEqual(self.missing(), [1])

    def test_empty_handler(self):
        self.edit("lib/actions.rb", 'call(w, "WriteHeader", 204)', "nil")
        self.assertEqual(self.missing(), [1])

    def test_dead_response(self):
        self.edit(
            "lib/actions.rb",
            'call(w, "WriteHeader", 204)',
            'unused = ->() { call(w, "WriteHeader", 204) }',
        )
        self.assertEqual(self.missing(), [1])

    def test_invalid_programs(self):
        for name, old, new in (
            ("lib/program.rb", '"routes"', '"absent"'),
            ("lib/program.rb", '"GET"', '"POST"'),
            ("lib/program.rb", "require_relative 'actions.rb'", ""),
            ("lib/actions.rb", 'register("", "serve"', 'register("", "routes"'),
            ("lib/actions.rb", '"GET /private"', '"GET /public"'),
            ("lib/actions.rb", "return m", "nil"),
            ("lib/actions.rb", "def initialize_types", "def invalid("),
            ("lib/actions.rb", "->(w, r)", "->(w)"),
            ("lib/dispatch.rb", "initialize_types", "nil"),
            ("config/application.rb", ".serve(route, env)", ".skip(route, env)"),
            ("lib/rack.rb", "fn.call", "something.call"),
        ):
            with self.subTest(name=name, old=old):
                native_rails_fixture(self.app)
                self.edit(name, old, new)
                self.assertEqual(self.missing(), [1])

    def second_handler(self):
        self.routes.append(
            {"method": "POST", "path": "/next", "target": "func@main.go:6:2"}
        )
        self.edit(
            "config/routes.rb",
            "\nend\n",
            '\n  post "/next", to: bind.call("POST", "/next", "func@main.go:6:2", "main.go", 6), format: false\nend\n',
        )
        self.edit("lib/program.rb", '"/private"]]', '"/private"], ["POST", "/next"]]')
        self.edit(
            "lib/actions.rb",
            "return m",
            """invoke("", "attach", m)
      return m
      nil
    })
    register("", "attach", ->(x) {
      call(x, "HandleFunc", "POST /next", ->(w, r) { call(w, "WriteHeader", 201) })""",
        )

    def test_one_of_two_handlers_removed(self):
        self.second_handler()
        self.assertEqual(self.missing(), [])
        self.edit("lib/actions.rb", 'call(w, "WriteHeader", 201)', "nil")
        self.assertEqual(self.missing(), [2])

    def check_package_helpers(self, cases, entry='invoke("", "@helper1", "blue")'):
        self.second_handler()
        self.edit(
            "lib/actions.rb",
            'call(w, "WriteHeader", 204)',
            f'call(w, "Write", cast("[]byte", {entry}))',
        )
        path = self.app / "lib" / "actions.rb"
        source = path.read_text()
        for replacement, expected in cases:
            with self.subTest(replacement=replacement):
                path.write_text(source)
                self.edit(
                    "lib/actions.rb",
                    'register("", "serve"',
                    replacement + '\n    register("", "serve"',
                )
                self.assertEqual(self.missing(), expected)

    def test_missing_package_helper(self):
        registration = 'register("", "@helper1", ->(v) { return v; nil })'
        invalid = (
            "",
            registration.replace("@helper1", "@helper2"),
            registration.replace('""', '"Other"'),
            registration.replace("->(v)", "->(v, x)"),
            registration.replace("return v", "nil"),
            registration.replace("return v", "if v; return v; end"),
            registration.replace("return v", "return nil"),
            registration.replace("return v", "return nil; return v"),
            registration.replace("return v", "unused = ->() { return v }"),
            registration + "\n" + registration,
        )
        self.check_package_helpers((source, [1]) for source in invalid)

    def test_package_helper_return_paths(self):
        cases = (
            ("if err != nil; return v; end; return value", []),
            ("if err != nil; return v; else; return value; end", []),
            (
                "if err; return v; elsif value; return value; else; return [v, nil]; end",
                [],
            ),
            ("if err != nil; return v; end; return nil", [1]),
            ("if err != nil; return v; end; return", [1]),
            ("if err != nil; return nil; end; return value", [1]),
            ("if err != nil; return; else; return value; end", [1]),
            ("if err != nil; return v; else; return nil; end", [1]),
            ("if err != nil; if v; return nil; end; return v; end; return value", [1]),
            ("unless err; return (nil); end; return v", [1]),
            ("return nil if err; return value", [1]),
        )
        prefix = 'register("", "@helper1", ->(v) { value, err = invoke("url", "QueryUnescape", v); '
        self.check_package_helpers(
            (prefix + body + "; nil })", expected) for body, expected in cases
        )

    def test_entry_calls_local_helper(self):
        ordinary = (
            'register("", "label", ->(v) { return invoke("", "@helper1", v); nil })\n'
        )
        final = 'register("", "@helper1", ->(v) { return v; nil })'
        self.check_package_helpers(
            (
                (ordinary + final, []),
                (ordinary, [1]),
                (ordinary + final.replace("return v", "return nil"), [1]),
                (ordinary.replace("->(v)", "->(v, extra)") + final, [1]),
                (ordinary.replace("@helper1", "label"), [1]),
                (ordinary.replace("@helper1", "len"), []),
                ("", [1]),
            ),
            'invoke("", "label", "blue")',
        )

    def test_method_calls_local_helper(self):
        ordinary = 'register("Paint", "label", ->(p, v) { return invoke("", "@helper1", v); nil })\n'
        final = 'register("", "@helper1", ->(v) { return v; nil })'
        self.check_package_helpers(
            (
                (ordinary + final, []),
                (ordinary, [1]),
                (ordinary.replace("->(p, v)", "->(v)") + final, [1]),
                (ordinary.replace("Paint", "Note") + final, [1]),
            ),
            'typed_call("Paint", p, "label", "blue")',
        )

    def test_nested_package_helpers(self):
        chain = """register("", "@helper1", ->(v) { return invoke("", "@helper2", v); nil })
    register("", "@helper2", ->(v) { return invoke("", "@helper3", v); nil })
    """
        last = 'register("", "@helper3", ->(v) { return v; nil })'
        self.check_package_helpers(
            (
                (chain + last, []),
                (chain, [1]),
                (chain + last.replace("->(v)", "->(v, x)"), [1]),
                (chain + last.replace("return v", "return nil"), [1]),
                (chain.replace("@helper3", "@helper1"), [1]),
                (chain.replace("@helper3", "@helper2"), [1]),
            )
        )

    def test_repeated_package_helper(self):
        self.second_handler()
        self.edit(
            "lib/actions.rb",
            'register("", "serve"',
            """register("", "@helper1", ->(v) {
      value, err = invoke("url", "QueryUnescape", v)
      if err != nil
        return v
      end
      return value
      nil
    })
    """
            + 'register("", "serve"',
        )
        first = 'invoke("", "@helper1", "blue")'
        second = 'invoke("", "@helper1", "green")'
        self.edit(
            "lib/actions.rb",
            'call(w, "WriteHeader", 204)',
            f'call(w, "Write", {first}); call(w, "Write", {second})',
        )
        self.assertEqual(self.missing(), [])
        path = self.app / "lib" / "actions.rb"
        source = path.read_text()
        for replacement in (
            'invoke("", "@helper1")',
            'invoke("", "@helper1", "green", "extra")',
            'invoke("other", "@helper1", "green")',
            'other.invoke("", "@helper1", "green")',
            'invoke("", "@helper2", "green")',
        ):
            with self.subTest(replacement=replacement):
                path.write_text(source)
                self.edit("lib/actions.rb", second, replacement)
                self.assertEqual(self.missing(), [1])

    def test_shared_package_helper(self):
        self.second_handler()
        for status in (201, 204):
            self.edit(
                "lib/actions.rb",
                f'call(w, "WriteHeader", {status})',
                f'call(w, "WriteHeader", invoke("", "@helper4", {status}))',
            )
        self.assertEqual(self.missing(), [1, 2])
        self.edit(
            "lib/actions.rb",
            'register("", "serve"',
            'register("", "@helper4", ->(v) { return v; nil })\n    register("", "serve"',
        )
        self.assertEqual(self.missing(), [])
        self.edit("lib/actions.rb", "return v", 'return invoke("", "@helper5", v)')
        self.assertEqual(self.missing(), [1, 2])

    def test_root_wildcard(self):
        self.routes[0]["path"] = "/*parts"
        self.edit("lib/program.rb", "/private", "/*parts")
        self.edit("lib/actions.rb", "/private", "/{parts...}")
        self.edit(
            "config/routes.rb",
            '"/private", to: bind.call("GET", "/private"',
            '"/(*parts)", to: bind.call("GET", "/*parts"',
        )
        self.assertEqual(self.missing(), [])

    def test_no_following_links(self):
        path = self.app / "lib/actions.rb"
        path.rename(self.app / "outside.rb")
        path.symlink_to("../outside.rb")
        self.assertEqual(self.missing(), [1])

    def test_template_wrapper_and_logged_listener(self):
        self.routes[0]["target"] = "guard(page(book))"
        self.edit("config/routes.rb", '"serve"', '"guard(page(book))"')
        self.edit("lib/program.rb", '"routes"', '"main"')
        path = self.app / "lib/actions.rb"
        original = """class ShiftedProgram
  def initialize_types
    register("", "main", ->() {
      invoke("slog", "SetDefault", logger)
      value, issue = load_text_templates()
      alias_book = value
      invoke("http", "HandleFunc", "GET /private", invoke("", "guard", invoke("", "page", alias_book)))
      invoke("log", "Fatal", invoke("http", "ListenAndServe", ":8080", nil))
      nil
    })
    register("", "guard", ->(inner) {
      return ->(w, r) { inner.call(w, r) }
      nil
    })
    register("", "page", ->(book) {
      return ->(w, r) { call(book, "ExecuteTemplate", w, "ink", nil) }
      nil
    })
  end
  def execute_text_template(template, writer, name, data)
    call(writer, "Write", template.templates.fetch(name).first)
  end
  def load_text_templates
    [TextTemplate.new({"ink" => ["blue"]}), nil]
  end
end
"""
        path.write_text(original)
        self.assertEqual(self.missing(), [])
        for before, after in (
            ("alias_book = value", "alias_book = missing"),
            ("value, issue = load_text_templates()", ""),
            ('"ink" => ["blue"]', ""),
            ('"ink" => ["blue"]', '"ink" => []'),
            ('call(book, "ExecuteTemplate"', 'call(missing, "ExecuteTemplate"'),
            ('"ExecuteTemplate", w', '"ExecuteTemplate", r'),
            ("inner.call(w, r)", "nil"),
            ("inner.call(w, r)", "inner.call(r, w)"),
            ("inner.call(w, r)", 'call(w, "WriteHeader", 204)'),
            ('"ListenAndServe"', '"Other"'),
        ):
            with self.subTest(before=before):
                path.write_text(original)
                self.edit("lib/actions.rb", before, after)
                self.assertEqual(self.missing(), [1])
