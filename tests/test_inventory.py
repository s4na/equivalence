"""Inventory syntactic route candidates without loading application code."""

import tempfile
import unittest
from pathlib import Path

from equivalence.inventory import inventory
from equivalence.model import Unsupported
from equivalence.rails_routes import resolve_route


class RouteInventory(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.rails, self.go = root / "left", root / "right"
        self.config = self.rails / "config/routes.rb"
        self.config.parent.mkdir(parents=True)
        self.go.mkdir()

    def test_nested_namespaces_resources_and_module_factories(self):
        self.config.write_text("""
            raise "must never run"
            Rails.application.routes.draw do
              namespace :v1 do
                namespace :api do
                  get 'kits/:kit/parts/:id', to: 'parts#show', as: :part
                end
              end
              resources :books, only: %i[index show]
              scope format: false, constraints: { id: /[0-9]+/ } do
                resources :tags, only: :index
                resources :pens, only: [:show]
              end
              post '/books' => 'books#create', as: :new_book
            end
        """)
        module = self.go / "apps/library"
        module.mkdir(parents=True)
        (module / "go.mod").write_text("module example.invalid/library\n")
        (module / "routes.go").write_text("""
            package library
            func init() { panic("must never run") }
            func build(mux *http.ServeMux) {
              mux.HandleFunc("GET /v1/api/kits/{a}/parts/{b}", wrap(c.part))
              http.HandleFunc("POST /books", c.create)
              mux.HandleFunc(`GET /books/{book}`, func() {})
              mux.Handle("GET /books", auth(handler))
              mux.HandleFunc("GET /books/{code}", c.show)
              mux.HandleFunc("PUT /books/{book}", c.update)
            }
        """)
        result = inventory(self.rails, self.go)
        self.assertEqual(
            result["shared"],
            ["GET /books", "GET /books/:", "GET /v1/api/kits/:/parts/:", "POST /books"],
        )
        self.assertEqual(result["left_only"], ["GET /pens/:", "GET /tags"])
        self.assertEqual(result["right_only"], ["PUT /books/:"])
        self.assertEqual(result["left"]["scanned"], 5)
        self.assertEqual(result["right"]["scanned"], 6)
        self.assertEqual(result["left"]["unsupported"], 0)
        self.assertEqual(result["right"]["duplicates"], 1)

    def test_dynamic_and_unsupported_contexts_are_counted(self):
        self.config.write_text("""
            get '/outside', to: 'd#a'
            Rails.application.routes.draw do
              get "/#{prefix}/one", to: 'd#a'
              get '/maybe', to: 'd#a' if enabled
              namespace :shop, path: 'store' do
                get '/item', to: 'd#a'
              end
              scope '/special' do
                resources :tags, only: :show
              end
              resources :things, only: actions
              match '/both', via: [:get, :post]
              get '/good', to: 'd#a'
            end
        """)
        (self.go / "main.go").write_text("""
            package api
            func start() {
              http.HandleFunc("GET /good", ready)
              mux.HandleFunc(path, dynamic)
              mux.HandleFunc("GET " + name, dynamic)
              mux.HandleFunc("/no-method", index)
              mux.HandleFunc("GET /static/{rest...}", index)
            }
        """)
        result = inventory(self.rails, self.go)
        self.assertEqual(result["shared"], ["GET /good"])
        self.assertEqual(
            result["left_only"], ["GET /special/tags/:", "GET /store/item"]
        )
        self.assertEqual(result["right_only"], ["GET /static/*"])
        self.assertEqual(result["left"]["unsupported"], 5)
        self.assertEqual(result["right"]["unsupported"], 3)

    def test_custom_paths_leave_controller_names_and_foreign_keys_intact(self):
        self.config.write_text("""
            Rails.application.routes.draw do
              namespace "workshop", path: "/factory/" do
                resources :drawers, path: "parts/boxes", param: :code, only: [:show] do
                  resource :lock, path: :seal, only: [:show, :update]
                  get :catalog, on: :collection
                end
              end
              namespace :gallery, path: nil do
                resources :photos, only: :index
              end
              namespace :rooted, path: "" do
                resources :signs, path: "/boards", only: :index
              end
            end
        """)
        (self.go / "routes.go").write_text("""
            package api
            func install() {
              mux.HandleFunc("GET /factory/parts/boxes/{box}", read)
              mux.HandleFunc("GET /factory/parts/boxes/{box}/seal", view)
              mux.HandleFunc("PATCH /factory/parts/boxes/{box}/seal", edit)
              mux.HandleFunc("PUT /factory/parts/boxes/{box}/seal", edit)
              mux.HandleFunc("GET /factory/parts/boxes/catalog", list)
              mux.HandleFunc("GET /boards", boards)
              mux.HandleFunc("GET /photos", photos)
            }
        """)
        result = inventory(self.rails, self.go)
        self.assertEqual(result["left"]["unsupported"], 0)
        self.assertEqual(len(result["shared"]), 7)
        self.assertEqual(
            resolve_route(self.rails, "/photos")["controller"], "gallery/photos"
        )
        self.assertEqual(result["left_only"] + result["right_only"], [])
        route = resolve_route(self.rails, "PUT /factory/parts/boxes/one/seal")
        self.assertEqual(route["controller"], "workshop/locks")
        self.assertEqual(route["params"], ["drawer_code"])
        self.assertEqual(route["action"], "update")
        self.assertEqual(
            resolve_route(self.rails, "/boards")["controller"], "rooted/signs"
        )
        with self.assertRaises(Unsupported):
            resolve_route(self.rails, "/workshop/drawers/one/lock")

    def test_unsupported_parent_paths_never_emit_child_candidates(self):
        self.config.write_text("""
            Rails.application.routes.draw do
              namespace :lab, path: "v#{version}" do
                get "ready", to: "status#show"
              end
              resources :parts, path: custom, only: :index do
                resource :cover, only: :show
              end
              resource :gauge, path: "a", path: "b"
              resources :photos, path: nil, only: :index
              resources :parts, path: "other/:controller", only: :index
            end
        """)
        result = inventory(self.rails, self.go)
        self.assertEqual(result["left"]["unsupported"], 6)
        self.assertEqual(result["left_only"], [])
        with self.assertRaises(Unsupported):
            resolve_route(self.rails, "/parts/1/cover")

    def test_match_expands_only_the_declared_methods(self):
        self.config.write_text("""
            Rails.application.routes.draw do
              namespace :workshop, path: "repairs" do
                match "history/:year", to: "records#read", via: [:get, :post]
                resources :stations, path: "desks", param: :slug, only: [] do
                  match :audit, via: %i[patch put], on: :member
                end
              end
              match "check" => "logs#read", via: "GET"
            end
        """)
        (self.go / "routes.go").write_text("""
            package api
            func install() {
              mux.HandleFunc("GET /repairs/history/{year}", read)
              mux.HandleFunc("POST /repairs/history/{year}", read)
              mux.HandleFunc("PATCH /repairs/desks/{key}/audit", audit)
              mux.HandleFunc("PUT /repairs/desks/{key}/audit", audit)
              mux.HandleFunc("GET /check", check)
            }
        """)
        result = inventory(self.rails, self.go)
        self.assertEqual(result["left"]["unsupported"], 0)
        self.assertEqual(len(result["shared"]), 5)
        self.assertEqual(result["left_only"] + result["right_only"], [])
        for method in ("GET", "POST"):
            route = resolve_route(self.rails, method + " /repairs/history/2012")
            self.assertEqual(route["controller"], "workshop/records")
            self.assertEqual(route["action"], "read")
            self.assertEqual(route["params"], ["year"])
        for method in ("PATCH", "PUT"):
            route = resolve_route(self.rails, method + " /repairs/desks/k/audit")
            self.assertEqual(route["controller"], "workshop/stations")
            self.assertEqual(route["action"], "audit")
            self.assertEqual(route["params"], ["slug"])
        with self.assertRaises(Unsupported):
            resolve_route(self.rails, "POST /repairs/desks/k/audit")

    def test_unsupported_match_never_emits_a_partial_method_list(self):
        for options in (
            "",
            ", via: []",
            ", via: :all",
            ", via: [:post, :all]",
            ", via: [:get, method_name]",
            ", via: [:get, *other]",
            ", via: %I[post #{verb}]",
            ", via: :get, via: :post",
            ", via: :post, **options",
            ", via: [:get, :get]",
        ):
            with self.subTest(options=options):
                self.config.write_text(f"""
                    Rails.application.routes.draw do
                      match "reports", to: "records#list"{options}
                      get "reports", to: "fallback#index"
                    end
                """)
                result = inventory(self.rails, self.go)
                self.assertEqual(result["left"]["unsupported"], 1)
                self.assertEqual(result["left"]["duplicates"], 0)
                self.assertEqual(result["left_only"], ["GET /reports"])
                self.assertIn(
                    "possible_shadow_line", resolve_route(self.rails, "GET /reports")
                )

    def test_prefix_and_tail_captures_are_not_single_segment_matches(self):
        self.config.write_text("""
            Rails.application.routes.draw do
              get "scans/v:revision", to: "drawings#show"
              get "bundles/:version/*entry", to: "bundles#read"
              get "covers/:name", to: "covers#show"
            end
        """)
        (self.go / "main.go").write_text("""
            package api
            func install() {
              mux.HandleFunc("GET /scans/{rev}", scan)
              mux.Handle("GET /bundles/{id}/{asset...}", files)
              mux.Handle("GET /covers/{name...}", cover)
            }
        """)
        result = inventory(self.rails, self.go)
        self.assertEqual(result["shared"], ["GET /bundles/:/*"])
        self.assertEqual(result["left_only"], ["GET /covers/:", "GET /scans/v:"])
        self.assertEqual(result["right_only"], ["GET /covers/*", "GET /scans/:"])
        for endpoint in ("GET /scans/v:", "/scans/v:revision", "/scans/v23"):
            self.assertEqual(
                resolve_route(self.rails, endpoint)["params"], ["revision"]
            )
        for endpoint in ("GET /bundles/:/*", "/bundles/2/a/b", "/bundles/1/leaf"):
            self.assertEqual(
                resolve_route(self.rails, endpoint)["params"], ["version", "entry"]
            )
        for endpoint in ("/scans/v", "/scans/23", "/bundles/1", "/covers/*"):
            with self.subTest(endpoint=endpoint), self.assertRaises(Unsupported):
                resolve_route(self.rails, endpoint)

    def test_invalid_or_repeated_captures_do_not_create_candidates(self):
        self.config.write_text("""
            Rails.application.routes.draw do
              get "files/*path/details", to: "files#read"
              get "files/:id/r:id", to: "files#read"
              get "files/:id/*id", to: "files#read"
              get "files/{name...}", to: "files#read"
            end
        """)
        (self.go / "main.go").write_text("""
            package api
            func install() {
              mux.HandleFunc("GET /files/{path...}/more", more)
              mux.HandleFunc("GET /files/{id}/{id...}", duplicate)
              mux.HandleFunc("GET /files/*path", literal)
              mux.HandleFunc("GET /files/{...}", missing)
            }
        """)
        result = inventory(self.rails, self.go)
        for side in ("left", "right"):
            self.assertEqual(result[side]["unsupported"], 4)
        self.assertEqual(
            result["shared"] + result["left_only"] + result["right_only"], []
        )

    def test_tail_capture_respects_an_earlier_narrower_route(self):
        self.config.write_text("""
            Rails.application.routes.draw do
              get "boxes/:code", to: "boxes#show"
              get "boxes/*key", to: "assets#show"
            end
        """)
        self.assertEqual(resolve_route(self.rails, "/boxes/x")["controller"], "boxes")
        self.assertEqual(
            resolve_route(self.rails, "/boxes/x/y")["controller"], "assets"
        )
        self.config.write_text("""
            Rails.application.routes.draw do
              get "boxes/*key/preview", to: "assets#preview"
              get "boxes/:code/preview", to: "boxes#preview"
            end
        """)
        self.assertIn(
            "possible_shadow_line", resolve_route(self.rails, "/boxes/x/preview")
        )

    def test_literal_defaults_are_overridden_only_by_required_captures(self):
        self.config.write_text("""
            Rails.application.routes.draw do
              resources :regions, only: [] do
                scope defaults: { region_id: "west" } do
                  resources :drawings, only: :show, defaults: { format: :json }
                end
              end
              get "tools/:code", to: "tools#show", defaults: { code: 3 }
            end
        """)
        route = resolve_route(self.rails, "/regions/east/drawings/1")
        self.assertEqual(route["controller"], "drawings")
        self.assertEqual(route["params"], ["region_id", "id"])
        self.assertEqual(resolve_route(self.rails, "/tools/8")["params"], ["code"])
        with self.assertRaises(Unsupported):
            resolve_route(self.rails, "/regions/drawings/1")
        for defaults in (
            'other: "fixed"',
            'action: "create"',
            'controller: "other"',
            'id: "#{lookup}"',
            'id: "a", id: "b"',
            "id: dynamic",
            "**options",
        ):
            with self.subTest(defaults=defaults):
                self.config.write_text(f"""
                    Rails.application.routes.draw do
                      scope defaults: {{ {defaults} }} do
                        resources :drawings, only: :show
                      end
                    end
                """)
                with self.assertRaises(Unsupported):
                    resolve_route(self.rails, "/drawings/2")

    def test_skip_tests_symlinks_and_invalid_syntax(self):
        self.config.write_text("Rails.application.routes.draw { get '/', to: 'd#a' }")
        (self.rails / "other.rb").write_text("get '/more', to: 'd#a'")
        source = 'package api\nfunc start() { mux.HandleFunc("GET /bad", test) }'
        for name in ("vendor/a.go", "testdata/b.go", "tests/c.go", "d_test.go"):
            path = self.go / name
            path.parent.mkdir(exist_ok=True)
            path.write_text(source)
        (self.go / "link.go").symlink_to(self.go / "d_test.go")
        (self.go / "nested").symlink_to(self.go / "vendor", target_is_directory=True)
        (self.go / "broken.go").write_text(source + " func broken(")
        result = inventory(self.go, self.rails)
        self.assertEqual(result["left_only"], [])
        self.assertEqual(result["right_only"], ["GET /"])
        self.assertEqual(result["right"]["files"], 1)
        self.assertEqual(result["left"]["files"], 1)
        self.assertEqual(result["left"]["syntax_errors"], 1)

    def test_oversized_file_cannot_look_like_a_partial_inventory(self):
        self.config.write_text("Rails.application.routes.draw {}")
        with (self.go / "big.go").open("wb") as f:
            f.truncate(4 * 1024 * 1024 + 1)
        with self.assertRaises(Unsupported):
            inventory(self.rails, self.go)

    def test_root_singleton_resources_and_excluded_actions(self):
        self.config.write_text("""
            Rails.application.routes.draw do
              root 'pages#home', as: :home
              resources :notes, except: %i[edit new update destroy create] do
                get 'dynamic', on: dynamic
              end
              resource :account, only: [:update, :show]
            end
        """)
        (self.go / "main.go").write_text("""
            package main
            func main() {
              http.HandleFunc("GET /{$}", home)
              http.HandleFunc("GET /notes", list)
              http.HandleFunc("GET /notes/{key}", show)
              http.HandleFunc("PATCH /account", update)
              http.HandleFunc("GET /", fallback)
            }
        """)
        report = inventory(self.rails, self.go)
        self.assertEqual(
            report["shared"], ["GET /", "GET /notes", "GET /notes/:", "PATCH /account"]
        )
        self.assertEqual(report["left_only"], ["GET /account", "PUT /account"])
        self.assertEqual(report["left"]["unsupported"], 1)
        self.assertEqual(report["right"]["unsupported"], 1)

    def test_nested_resources_keep_each_parent_boundary(self):
        self.config.write_text("""
            Rails.application.routes.draw do
              resources :sites, only: [] do
                scope module: :site do
                  resources :shelves, only: [], param: :code do
                    resource :usage, only: :show
                    collection do
                      resource :stock, only: :show
                    end
                    get :covers, on: :collection
                    get :details, on: :member
                  end
                end
              end
              resource :session, only: [] do
                audit :read do
                  resources :logs, only: :index
                end
              end
            end
        """)
        plain = inventory(self.rails, self.go)
        self.assertEqual(plain["left"]["unsupported"], 1)
        result = inventory(self.rails, self.go, wrappers=["audit"])
        self.assertEqual(
            result["left_only"],
            sorted(
                [
                    "GET /sites/:/shelves/:/usage",
                    "GET /sites/:/shelves/stock",
                    "GET /sites/:/shelves/covers",
                    "GET /sites/:/shelves/:/details",
                    "GET /session/logs",
                ]
            ),
        )
        self.assertEqual(result["assumed_transparent"], ["audit"])
        with self.assertRaises(Unsupported):
            inventory(self.rails, self.go, wrappers=["scope"])

    def test_explicit_nested_paths_match_literal_selector_registrations(self):
        self.config.write_text("""
            Rails.application.routes.draw do
              scope path: "/v2/" do
                resources :depots, only: [], param: :code do
                  nested do
                    scope path: ":zone", module: :shipping do
                      resources :parcels, only: :show
                    end
                    scope path: "counter" do
                      resource :meter, only: :update
                    end
                  end
                end
              end
            end
        """)
        (self.go / "main.go").write_text("""
            package api
            func install() {
              app.public.mux.Handle("GET /v2/depots/{d}/" + "{z}/parcels/{p}", read)
              for _, method := range []string{"PATCH", `PUT`} {
                app.mux.HandleFunc(method + " /v2/depots/{d}/counter/meter", update)
              }
            }
        """)
        result = inventory(self.rails, self.go)
        self.assertEqual(
            result["shared"],
            [
                "GET /v2/depots/:/:/parcels/:",
                "PATCH /v2/depots/:/counter/meter",
                "PUT /v2/depots/:/counter/meter",
            ],
        )
        self.assertEqual(result["left_only"] + result["right_only"], [])
        route = resolve_route(self.rails, "GET /v2/depots/4/west/parcels/5")
        self.assertEqual(route["params"], ["depot_code", "zone", "id"])
        self.assertEqual(route["controller"], "shipping/parcels")

    def test_literal_range_reuses_the_same_binding_within_each_pattern(self):
        self.config.write_text("Rails.application.routes.draw {}")
        (self.go / "main.go").write_text("""
            package api
            func install() {
              for _, key := range []string{"north", "east"} {
                base := "/v2/" + key
                srv.mux.HandleFunc("GET " + base, srv.list)
                srv.mux.Handle("POST " + base + "/" + key, wrap(srv.add))
              }
            }
        """)
        report = inventory(self.go, self.rails)
        self.assertEqual(report["left"]["scanned"], 2)
        self.assertEqual(report["left"]["unsupported"], 0)
        self.assertEqual(
            report["left_only"],
            [
                "GET /v2/east",
                "GET /v2/north",
                "POST /v2/east/east",
                "POST /v2/north/north",
            ],
        )

    def test_unresolved_or_mutable_go_bindings_never_emit_partial_routes(self):
        self.config.write_text("Rails.application.routes.draw {}")
        (self.go / "main.go").write_text("""
            package api
            func install() {
              find().mux.Handle("GET /filtered", read)
              table[0].HandleFunc("GET /indexed", read)
              for _, p := range []string{"/ok", other} { m.Handle("GET "+p, read) }
              for _, p := range []string{"/first", 3: "/last"} { m.Handle("GET "+p, read) }
              for _, p := range []string{"/old"} {
                p = transform(p)
                m.Handle("GET "+p, read)
              }
              for _, p := range []string{"/x"} {
                m.Handle("GET "+p, bind(&p))
                m.Handle("PUT "+p, write)
              }
              for _, p := range []string{"/y"} {
                m.Handle(dynamic(&p), read)
                m.Handle("PUT "+p, write)
              }
              for _, p := range []string{"/z"} {
                if ok { m.Handle("GET "+p, read) }
              }
              for _, p = range []string{"/changed"} { m.Handle("GET "+p, read) }
              for p := range []string{"/index"} { m.Handle("GET "+p, read) }
            }
        """)
        report = inventory(self.rails, self.go)
        self.assertEqual(report["right"]["syntax_errors"], 0)
        self.assertEqual(report["right"]["unsupported"], 12)
        self.assertEqual(report["right_only"], [])

    def test_range_exit_and_invalid_encoding_do_not_invent_registrations(self):
        self.config.write_text("Rails.application.routes.draw {}")
        (self.go / "bad.go").write_bytes(
            b'package api\nfunc setup() { m.Handle("GET /" + "\xff", h) }'
        )
        (self.go / "main.go").write_text("""
            package api
            func install() {
              for _, p := range []string{"/first", "/second"} {
                m.Handle("GET "+p, read)
                if stop { break }
              }
            }
        """)
        report = inventory(self.rails, self.go)
        self.assertEqual(report["right"]["syntax_errors"], 1)
        self.assertEqual(report["right"]["unsupported"], 1)
        self.assertEqual(report["right_only"], [])

    def test_reject_ambiguous_scope_paths_and_unbound_nested_blocks(self):
        self.config.write_text("""
            Rails.application.routes.draw do
              nested do
                get "unbound", to: "data#read"
              end
              scope path: variable do
                resources :unstable, only: :index
              end
              scope path: "a", path: "b" do
                get "ambiguous", to: "data#read"
              end
              resources :bins, only: [] do
                scope path: "before" do
                  resources :parts, only: :index
                end
                scope path: "unclear" do
                  nested do
                    resources :notes, only: :index
                  end
                end
              end
            end
        """)
        report = inventory(self.rails, self.go)
        self.assertEqual(report["left"]["unsupported"], 5)
        self.assertEqual(report["left_only"], [])
        with self.assertRaises(Unsupported):
            inventory(self.rails, self.go, wrappers=["nested"])

    def test_expansion_limit_applies_to_the_entire_declaration(self):
        self.config.write_text("Rails.application.routes.draw {}")
        for count in (32, 33):
            paths = ", ".join(f'"/n{i}"' for i in range(count))
            (self.go / "main.go").write_text(
                f"package api\nfunc routes() {{ for _, p := range []string{{{paths}}} {{"
                'srv.mux.Handle("GET "+p, read) } }'
            )
            report = inventory(self.rails, self.go)
            self.assertEqual(report["right"]["unsupported"], int(count == 33))
            self.assertEqual(len(report["right_only"]), 32 if count == 32 else 0)
