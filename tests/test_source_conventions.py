"""Positional Rails paths and convention-based Active Record lookups."""

import tempfile
import unittest
from pathlib import Path

from equivalence import trace_rails
from equivalence.inventory import inventory
from equivalence.model import Unsupported
from equivalence.rails_routes import resolve_route


class SourceConventions(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def add(self, path, source):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source)

    def draw(self, routes):
        self.add("config/routes.rb", f"Rails.application.routes.draw do\n{routes}\nend")

    def test_positional_scope_keeps_path_variables_and_module_separate(self):
        self.draw("""
          scope :station, "rev/:lang", module: :catalog, defaults: { format: :json } do
            resources :gauges, only: :show, param: :code
          end
        """)
        self.assertEqual(
            inventory(self.root, self.root)["shared"], ["GET /station/rev/:/gauges/:"]
        )
        target = resolve_route(self.root, "/station/rev/en/gauges/east")
        self.assertEqual(target["controller"], "catalog/gauges")
        self.assertEqual(target["action"], "show")
        self.assertEqual(target["params"], ["lang", "code"])

    def test_dynamic_conflicting_and_constrained_scopes_remain_unknown(self):
        for args in (
            "prefix",
            '"#{prefix}"',
            ':station, path: "station"',
            ":station, format: false",
            ":station, defaults: { other: 1 }",
        ):
            self.draw(f"scope {args} do\nresources :gauges, only: :index\nend")
            with self.subTest(args=args), self.assertRaises(Unsupported):
                resolve_route(self.root, "/station/gauges")

    def trace(self, lookup, model=""):
        self.draw("resources :gauges, only: :index")
        self.add(
            "app/models/gauge.rb", f"class Gauge < ApplicationRecord\n{model}\nend"
        )
        self.add(
            "app/controllers/gauges_controller.rb",
            f"""
            class GaugesController < ApplicationController
              def index
                item = {lookup}
                render json: {{ reading: item.name }}
              end
            end
        """,
        )
        return trace_rails(self.root, "GET /gauges")

    def test_generated_finder_maps_aliased_columns_in_order(self):
        report = self.trace(
            "Gauge.find_by_label_and_zone!(params[:sensor], params[:area])",
            "alias_attribute :label, :code",
        )
        self.assertEqual(report["result"], "unknown")
        self.assertIn(
            "unverified dynamic finder columns", {g["reason"] for g in report["gaps"]}
        )
        (query,) = report["queries"]
        self.assertEqual(query["operation"], "find_by_label_and_zone!")
        self.assertEqual(set(query["arguments"]), {"code", "zone"})
        self.assertEqual(query["arguments"]["code"]["inputs"], ["sensor"])
        self.assertEqual(query["arguments"]["zone"]["inputs"], ["area"])
        self.assertEqual(set(report["outputs"][0]["paths"]), {"sensor", "area"})

    def test_generated_finder_keeps_relation_and_argument_sources_separate(self):
        report = self.trace(
            "Gauge.where(zone: params[:area]).find_by_code(params[:sensor])"
        )
        self.assertEqual(
            [q["operation"] for q in report["queries"]], ["where", "find_by_code"]
        )
        query = report["queries"][-1]
        self.assertEqual(query["receiver_inputs"], ["area"])
        self.assertEqual(query["inputs"], ["sensor"])
        self.assertEqual(set(report["outputs"][0]["paths"]), {"sensor", "area"})

    def test_generated_lookup_respects_explicit_method_definitions(self):
        report = self.trace(
            "Gauge.find_by_code(params[:sensor])",
            "def self.find_by_code(k); find_by(serial: k); end",
        )
        (query,) = report["queries"]
        self.assertEqual(query["operation"], "find_by")
        self.assertEqual(query["arguments"]["serial"]["inputs"], ["sensor"])
        custom = self.trace(
            "Gauge.find_by_code(params[:sensor])", "def self.find_by(value); nil; end"
        )
        self.assertEqual(custom["queries"], [])

    def test_invalid_receivers_arity_and_reserved_finders_do_not_supply_columns(self):
        for expr in (
            "Gauge.new.find_by_code(1)",
            "Gauge.first(2).find_by_code(1)",
            "Gauge.find_by_code_and_zone(1)",
            "Gauge.find_by_code_and_code(1, 2)",
            "Gauge.find_by_code(*values)",
            "Gauge.find_by_sql(params[:query])",
            "Gauge.find_by_token_for(:access, params[:value])",
            "Gauge.find_by_token_for!(:access, params[:value])",
        ):
            with self.subTest(expr=expr):
                report = self.trace(expr)
                self.assertFalse(
                    any(
                        q["operation"].startswith("find_by_") for q in report["queries"]
                    )
                )
