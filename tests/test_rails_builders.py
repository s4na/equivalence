"""A lookup can select a record without supplying all its attribute values."""

import tempfile
import unittest
from pathlib import Path

from equivalence import trace_rails


class BuilderFields(unittest.TestCase):
    def report(self, body, model=""):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        files = {
            "config/routes.rb": "Rails.application.routes.draw { resources :readings }",
            "app/models/reading.rb": "class Reading < ApplicationRecord; end",
            "app/models/zone.rb": "class Zone < ApplicationRecord; end",
            "app/models/setting.rb": f"class Setting < ApplicationRecord\n{model}\nend",
            "app/controllers/readings_controller.rb": f"""
                class ReadingsController < ApplicationController
                  def index
                    {body}
                  end
                end
            """,
        }
        for path, value in files.items():
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(value)
        return trace_rails(root, "GET /readings")

    def test_build_is_not_a_query_and_receivers_keep_their_own_values(self):
        report = self.report("""
          first = Setting.new(unit: params[:scale], offset: params[:shift])
          other = Setting.build(unit: params[:second])
          readings = Reading.where(scale: first.unit, minimum: other.unit)
          render json: { count: readings.count }
        """)
        where, count = report["queries"]
        self.assertEqual(where["arguments"]["scale"]["inputs"], ["scale"])
        self.assertEqual(where["arguments"]["minimum"]["inputs"], ["second"])
        self.assertEqual(report["outputs"][0]["inputs"], ["scale", "second"])
        self.assertEqual(count["model"], "Reading")

    def test_lookup_keys_are_not_assigned_to_every_filter_value(self):
        report = self.report(
            """
              data = params.permit(:cutoff, :mode, zones: [])
              option = params[:saved] ? Setting.find(params[:saved]) : Setting.resolve(data)
              render json: { total: option.matches.count }
            """,
            """
              store_accessor :preferences, :zones, :cutoff, :mode
              def self.resolve(data)
                find_by(signature: data.to_s) || build(data)
              end
              def zones
                Array(super).uniq
              end
              def matches
                Reading.where(zone: zones, minimum: cutoff)
              end
            """,
        )
        find, lookup, where, _ = report["queries"]
        self.assertEqual(find["inputs"], ["saved"])
        self.assertEqual(lookup["inputs"], ["cutoff", "mode", "zones"])
        self.assertEqual(where["arguments"]["zone"]["inputs"], ["zones"])
        self.assertEqual(where["arguments"]["minimum"]["inputs"], ["cutoff"])
        total = report["outputs"][0]
        self.assertIn("saved", total["guard_inputs"])
        self.assertIn(where["node"], total["paths"]["zones"])
        self.assertEqual(report["result"], "unknown")

    def test_branches_with_different_sources_for_the_same_attribute(self):
        report = self.report("""
          option = if params[:alternate]
            Setting.new(code: params[:a], salt: params[:b])
          else
            Setting.new(code: params[:c])
          end
          render json: { amount: Reading.where(unit: option.code).count }
        """)
        self.assertEqual(report["queries"][0]["inputs"], ["a", "c"])
        self.assertIn("alternate", report["outputs"][0]["guard_inputs"])

    def test_custom_class_builder_takes_priority(self):
        report = self.report(
            "render json: { unit: Setting.build(params[:value]).unit }",
            "def self.build(key); find_by!(unit: key); end",
        )
        self.assertEqual(report["queries"][0]["operation"], "find_by!")
        self.assertEqual(report["outputs"][0]["inputs"], ["value"])

    def test_built_associations_project_only_the_relevant_ids(self):
        report = self.report(
            """
              setting = Setting.new(zone_id: params[:region], reading_ids: params[:samples], sort: params[:mode])
              rows = Reading.where(area: setting.zone.id, id: setting.readings.ids)
              render json: { total: rows.count }
            """,
            "belongs_to :zone\nhas_many :readings",
        )
        self.assertEqual(report["queries"][0]["receiver_inputs"], ["samples"])
        predicates = report["queries"][1]["arguments"]
        self.assertEqual(predicates["area"]["inputs"], ["region"])
        self.assertEqual(predicates["id"]["inputs"], ["samples"])

    def test_record_assignment_exposes_the_foreign_key_to_builders_and_callbacks(self):
        report = self.report(
            """
              place = Zone.find(params[:area])
              pending = Setting.new(zone: place, mode: params[:choice])
              stored = Setting.create!(zone: place, mode: params[:choice])
              render json: { pending: pending.zone_id, stored: stored.origin }
            """,
            "belongs_to :zone\nbefore_create { self.origin = zone_id }",
        )
        for output in report["outputs"]:
            self.assertEqual(output["inputs"], ["area"])
        self.assertEqual(len(report["outputs"]), 2)
