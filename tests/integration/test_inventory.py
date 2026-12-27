"""Check the static inventory against Rails using only synthetic declarations."""

import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from equivalence.inventory import inventory

ROUTES = """
  root "pages#index"
  match "review" => "checks#check", via: [:get, :post]
  match "submit", to: "checks#save", via: :post
  namespace "tools", path: "/services/" do
    match "/", to: "portal#index", via: [:get, :head]
    resources :meters, path: "measurement/probes", only: %i[show index] do
      resource :sensor, path: :module, only: %i[show update]
      match :verify, via: %i[put patch], on: :member
      match "lookup", to: "meters#find", via: %w[GET HEAD], on: :collection
    end
  end
  namespace :kiosk, path: "" do
    resources :tickets, path: "coupons", only: :index
  end
  scope path: "api" do
    resources :entries, only: [] do
      root "records#show"
    end
  end
  resources :regions, only: [] do
    nested do
      scope path: ":locale", as: :localized do
        resources :prices, only: %i[index update]
      end
    end
  end
  namespace :api do
    resources :racks, except: [:destroy, :edit] do
      scope module: :racks do
        resource :capacity, only: [:show, :update]
        resources :shelves, param: :code, only: %i[index show] do
          get :labels, on: :collection
          get :audit, on: :member
          resource :status, only: :show
        end
      end
    end
  end
"""


class DeclaredRoutes(unittest.TestCase):
    def test_registered_verbs_and_placeholders(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "config").mkdir()
            (root / "config/routes.rb").write_text(
                "Rails.application.routes.draw do\n" + ROUTES + "end\n"
            )
            candidates = inventory(root, root)
        # Build a new route set with the same literal test data. No code
        # from an inspected application is ever passed to this process.
        output = subprocess.check_output(
            [
                "ruby",
                "-rrails",
                "-rjson",
                "-e",
                """
                app = ActionDispatch::Routing::RouteSet.new
                app.draw do
            """
                + ROUTES
                + """
                end
                puts JSON.generate(app.routes.map { |r| [r.verb, r.path.spec.to_s] })
            """,
            ],
            text=True,
            timeout=30,
        )
        expected = set()
        for method, path in json.loads(output):
            pattern = re.sub(r":\w+", ":", path.removesuffix("(.:format)"))
            expected.update(f"{verb} {pattern}" for verb in method.split("|"))
        self.assertGreater(len(expected), 10)
        self.assertEqual(candidates["left"]["unsupported"], 0)
        self.assertEqual(candidates["shared"], sorted(expected))
