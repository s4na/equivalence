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
  def invoke(owner, name, *args)
    @methods.fetch([owner, name]).call(*args)
  end
end
""",
        "lib/rack.rb": """class ShiftedProgram
  def serve(route, env)
    mux = build_mux
    fn = mux.fetch(route.values_at("method", "path"))
    fn.call(env["out"], env["in"])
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

    def test_one_of_two_handlers_removed(self):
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
        self.assertEqual(self.missing(), [])
        self.edit("lib/actions.rb", 'call(w, "WriteHeader", 201)', "nil")
        self.assertEqual(self.missing(), [2])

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
            ("inner.call(w, r)", "nil"),
            ('"ListenAndServe"', '"Other"'),
        ):
            with self.subTest(before=before):
                path.write_text(original)
                self.edit("lib/actions.rb", before, after)
                self.assertEqual(self.missing(), [1])
