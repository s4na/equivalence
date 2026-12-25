"""Inventory syntactic route candidates without loading application code."""

import tempfile
import unittest
from pathlib import Path

from equivalence.inventory import inventory
from equivalence.model import Unsupported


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
        self.assertEqual(result["left_only"], [])
        self.assertEqual(result["right_only"], [])
        self.assertEqual(result["left"]["unsupported"], 7)
        self.assertEqual(result["right"]["unsupported"], 4)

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
