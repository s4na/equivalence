"""Read one static controller target and its original path parameter names."""

import tempfile
import unittest
from pathlib import Path

from equivalence.model import Unsupported
from equivalence.rails_routes import resolve_route


class RailsRoutes(unittest.TestCase):
    def setUp(self):
        self.app = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.routes = self.app / "config/routes.rb"
        self.routes.parent.mkdir()

    def draw(self, routes):
        self.routes.write_text(
            'raise "must never run"\nRails.application.routes.draw do\n'
            + routes
            + "\nend\n"
        )

    def test_scope_and_resource_keep_controller_and_parameter_names_distinct(self):
        self.draw("""namespace :v3 do
          resources :factories, param: :code, only: [] do
            scope module: :equipment do
              resources :engines, controller: "motors", only: %i[show update] do
                resource :status, module: :readings, only: :show
              end
            end
          end
        end""")
        for endpoint in (
            "PATCH /v3/factories/:factory_code/engines/:id",
            "patch /v3/factories/west/engines/25?verbose=1",
            "PATCH /v3/factories/:/engines/:",
            "PATCH /v3/factories/{factory}/engines/{motor}",
        ):
            with self.subTest(endpoint=endpoint):
                self.assertEqual(
                    resolve_route(self.app, endpoint),
                    {
                        "controller": "v3/equipment/motors",
                        "action": "update",
                        "params": ["factory_code", "id"],
                        "pattern": "PATCH /v3/factories/:factory_code/engines/:id",
                        "line": 6,
                    },
                )
        status = resolve_route(self.app, "/v3/factories/east/engines/3/status")
        self.assertEqual(status["controller"], "v3/equipment/readings/statuses")
        self.assertEqual(status["params"], ["factory_code", "engine_id"])
        with self.assertRaises(Unsupported):
            resolve_route(self.app, "DELETE /v3/factories/east/engines/3")

    def test_nested_member_and_collection_paths(self):
        self.draw("""resources :meters, param: :serial do
          get :retest, on: :member
          collection do
            get :recent
          end
          post :reset
        end""")
        for endpoint, action, params in (
            ("GET /meters/12/retest", "retest", ["serial"]),
            ("POST /meters/12/reset", "reset", ["meter_serial"]),
            ("GET /meters/new", "new", []),
            ("GET /meters/recent", "recent", []),
            ("GET /meters/:serial", "show", ["serial"]),
        ):
            result = resolve_route(self.app, endpoint)
            self.assertEqual(result["action"], action)
            self.assertEqual(result["params"], params)

    def test_literal_routes_and_verified_custom_context(self):
        self.draw("""root to: "dashboard#home"
        namespace :lab do
          get "results/:batch" => "archive#list"
          report_mode :sample do
            get "items/:token", to: "/receipts#display"
          end
          resources :gauges, only: [] do
            get :summary, on: :collection
          end
        end""")
        self.assertEqual(resolve_route(self.app, "/")["action"], "home")
        summary = resolve_route(self.app, "/lab/gauges/summary")
        self.assertEqual(summary["controller"], "lab/gauges")
        self.assertEqual(summary["params"], [])
        self.assertEqual(
            resolve_route(self.app, "/lab/results/89")["controller"], "lab/archive"
        )
        with self.assertRaises(Unsupported):
            resolve_route(self.app, "/lab/items/5")
        result = resolve_route(self.app, "/lab/items/5", wrappers=["report_mode"])
        self.assertEqual(result["controller"], "receipts")
        self.assertEqual(result["params"], ["token"])

    def test_plain_capture_can_shadow_a_later_literal_route(self):
        self.draw('get "/:slug", to: "x#lookup"\nget "/r", to: "x#a"')
        route = resolve_route(self.app, "/r")
        self.assertEqual(route["action"], "lookup")
        self.assertEqual(route["params"], ["slug"])
        self.assertEqual(route["shadowed_literal_line"], 4)
        self.assertNotIn("shadowed_literal_line", resolve_route(self.app, "/q"))

    def test_resource_and_namespace_overlap_follows_registration_order(self):
        resources = "resources :drawings, only: :show, param: :code"
        group = """namespace :drawings do
          resources :drafts, only: %i[index show]
        end"""
        self.draw(resources + "\n" + group)
        route = resolve_route(self.app, "/drawings/drafts")
        self.assertEqual(route["controller"], "drawings")
        self.assertEqual(route["action"], "show")
        self.assertEqual(route["params"], ["code"])
        self.assertEqual(route["shadowed_literal_line"], 5)
        self.assertEqual(
            resolve_route(self.app, "/drawings/drafts/1")["controller"],
            "drawings/drafts",
        )
        self.draw(group + "\n" + resources)
        route = resolve_route(self.app, "/drawings/drafts")
        self.assertEqual(route["controller"], "drawings/drafts")
        self.assertEqual(route["action"], "index")
        self.assertEqual(route["params"], [])
        self.assertNotIn("shadowed_literal_line", route)

    def test_capture_overlap_requires_plain_unconditional_routes(self):
        for lines, endpoint in (
            ("resources :drawings, constraints: { id: /[0-9]+/ }", "/drawings/list"),
            ('get "/drawings/*rest", to: "d#read"', "/drawings/list"),
            ('get "/drawings/l:id", to: "d#read"', "/drawings/list"),
            ('get "/drawings/:id", to: "d#read"', "/drawings/list.json"),
            ('get "/drawings/:action", to: "d#read"', "/drawings/list"),
            ('get "/drawings/:id", to: lookup', "/drawings/list"),
            (
                'get "/drawings/:id", to: "d#read"\nget "/drawings/list", to: "d#new"',
                "/drawings/list",
            ),
        ):
            with self.subTest(lines=lines, endpoint=endpoint):
                self.draw(lines + f'\nget "{endpoint}", to: "d#list"')
                with self.assertRaises(Unsupported):
                    resolve_route(self.app, endpoint)

    def test_ambiguous_unsupported_or_conditional_targets(self):
        for declarations in (
            'get "/r", to: "x#a"\nget "/r", to: "x#b"',
            'get "/:slug", to: "x#lookup"\nget "/:code", to: "x#a"',
            'get "/r", to: "x#a" if enabled',
            'get "/r", to: generate_target',
            'get "/r", to: "x#a", constraints: { host: "example.invalid" }',
            'get "/r", to: "../x#a"',
            'get "/r", to: "x#a", via: :post',
            'get "/r", to: "x#a" do',
        ):
            with self.subTest(declarations=declarations):
                self.draw(declarations)
                with self.assertRaises(Unsupported):
                    resolve_route(self.app, "GET /r")

    def test_route_file_must_be_local(self):
        target = self.app / "elsewhere.rb"
        target.write_text('Rails.application.routes.draw { get "/t", to: "test#read" }')
        self.routes.symlink_to(target)
        with self.assertRaises(Unsupported):
            resolve_route(self.app, "/t")
