"""Trace column defaults and validation on model instances."""

import tempfile
import unittest
from pathlib import Path

from equivalence import trace_rails


class ModelDefaults(unittest.TestCase):
    def trace(self, model, action, statement, reader="amount"):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for path, value in {
            "config/routes.rb": "Rails.application.routes.draw { resources :meters }",
            "app/models/meter.rb": f"class Meter < ApplicationRecord\n{model}\nend",
            "app/controllers/meters_controller.rb": f"""
              class MetersController < ApplicationController
                def {action}
                  {statement}
                  render json: {{ result: item.{reader} }}
                end
              end
            """,
        }.items():
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(value)
        endpoint = "POST /meters" if action == "create" else "PATCH /meters/2"
        return trace_rails(root, endpoint)

    def test_conditional_default_is_part_of_the_insert_and_the_response(self):
        report = self.trace(
            "before_create { self.amount ||= low || high }",
            "create",
            "item = Meter.create!(params.permit(:low, :high, :amount, :unit))",
        )
        (write,) = report["queries"]
        expected = ["amount", "high", "low"]
        self.assertEqual(write["arguments"]["amount"]["inputs"], expected)
        self.assertEqual(write["arguments"]["unit"]["inputs"], ["unit"])
        output = report["outputs"][0]
        self.assertEqual(output["inputs"], expected)
        for key in expected:
            self.assertIn(write["node"], output["paths"][key])

    def test_named_defaults_follow_lifecycle_and_skip_direct_writes(self):
        model = """
          before_create :initialize_cost
          before_update :reprice
          def initialize_cost
            self.amount ||= low
          end
          def reprice
            self.amount ||= high
          end
        """
        report = self.trace(
            model, "create", "item = Meter.create!(low: params[:x], high: params[:y])"
        )
        self.assertEqual(report["outputs"][0]["inputs"], ["x"])
        for method, expected in (("update!", ["id", "y"]), ("update_columns", ["id"])):
            with self.subTest(method=method):
                report = self.trace(
                    model,
                    "update",
                    f"item = Meter.find(params[:id]); item.{method}(low: params[:x], high: params[:y])",
                )
                self.assertEqual(report["outputs"][0]["inputs"], expected)

    def test_first_save_of_a_built_record_applies_insert_callbacks(self):
        report = self.trace(
            "before_create { self.amount ||= low }",
            "create",
            "item = Meter.new(low: params[:start], mode: params[:mode]); item.save!",
        )
        (write,) = report["queries"]
        self.assertEqual(write["operation"], "save!")
        self.assertEqual(write["arguments"]["amount"]["inputs"], ["start"])
        self.assertEqual(report["outputs"][0]["inputs"], ["start"])
        self.assertIn(write["node"], report["outputs"][0]["paths"]["start"])

    def test_first_save_validates_the_current_attributes_after_valid(self):
        report = self.trace(
            """
            before_validation { self.low = raw }
            before_validation { self.raw = high }
            before_create { self.amount = low }
            """,
            "create",
            """item = Meter.new(raw: params[:initial], high: params[:next])
               item.valid?
               item.save!
               item.save!""",
        )
        insert, repeat = report["queries"]
        self.assertEqual(insert["arguments"]["amount"]["inputs"], ["next"])
        self.assertNotIn("amount", repeat["arguments"])
        result = report["outputs"][0]
        self.assertEqual(result["inputs"], ["next"])
        self.assertIn(insert["node"], result["paths"]["next"])

    def test_alternative_first_saves_do_not_share_persistence(self):
        report = self.trace(
            "before_create { self.amount = raw }",
            "create",
            """item = Meter.new(raw: params[:start])
               if params[:flag]
                 item.save!
               else
                 item.save!
               end""",
        )
        self.assertEqual(len(report["queries"]), 2)
        for write in report["queries"]:
            self.assertEqual(write["arguments"]["amount"]["inputs"], ["start"])

    def test_last_callback_wins_across_aliases_of_the_same_column(self):
        for first, last in (("amount", "total"), ("total", "amount")):
            with self.subTest(first=first):
                report = self.trace(
                    f"""
                    alias_attribute :amount, :total
                    before_validation {{ self.{first} = raw }}
                    before_create {{ self.{last} = other }}
                    """,
                    "create",
                    f"item = Meter.create!({last}: params[:old], raw: params[:a], other: params[:b])",
                )
                (write,) = report["queries"]
                self.assertEqual(report["outputs"][0]["inputs"], ["b"])
                self.assertNotIn("amount", write["arguments"])
                self.assertEqual(write["arguments"]["total"]["inputs"], ["b"])

    def test_update_of_a_built_record_inserts_with_the_latest_attributes(self):
        for method in ("update", "update!"):
            with self.subTest(method=method):
                report = self.trace(
                    """
                    alias_attribute :scale, :unit
                    before_create { self.amount = raw }
                    before_update { self.amount = unit }
                    """,
                    "create",
                    f"""item = Meter.new(raw: params[:seed], unit: params[:old])
                        item.{method}(scale: params[:replacement])""",
                )
                (write,) = report["queries"]
                self.assertEqual(write["operation"], method)
                self.assertEqual(report["outputs"][0]["inputs"], ["seed"])
                self.assertEqual(write["arguments"]["amount"]["inputs"], ["seed"])
                self.assertEqual(write["arguments"]["unit"]["inputs"], ["replacement"])
                self.assertNotIn("old", write["inputs"])
                self.assertIn(write["node"], report["outputs"][0]["paths"]["seed"])

    def test_second_update_uses_the_update_callback_without_constructor_inputs(self):
        report = self.trace(
            """
            before_create { self.amount = raw }
            before_update { self.amount = unit }
            """,
            "create",
            """item = Meter.new(raw: params[:seed], unit: params[:old])
               item.update!(unit: params[:initial])
               item.update!(unit: params[:replacement])""",
        )
        insert, update = report["queries"]
        self.assertEqual(insert["arguments"]["amount"]["inputs"], ["seed"])
        self.assertEqual(update["receiver_inputs"], [])
        self.assertEqual(report["outputs"][0]["inputs"], ["replacement"])

    def test_before_save_replaces_column_before_update(self):
        report = self.trace(
            "before_save :convert\ndef convert; self.amount = raw.to_i; end",
            "update",
            "item = Meter.find(params[:id]); item.update!(amount: params[:old], raw: params[:new])",
        )
        self.assertEqual(report["outputs"][0]["inputs"], ["id", "new"])
        self.assertEqual(
            report["queries"][-1]["arguments"]["amount"]["inputs"], ["new"]
        )

    def test_known_truthy_attribute_skips_default(self):
        report = self.trace(
            "before_create { self.amount ||= low }",
            "create",
            "item = Meter.create!(amount: 0, low: params[:unused])",
        )
        self.assertEqual(report["outputs"][0]["inputs"], [])

    def test_validation_changes_the_field_before_a_lookup(self):
        report = self.trace(
            "before_validation { self.amount = raw.to_i }",
            "create",
            """probe = Meter.new(raw: params[:readout], offset: params[:bias])
               probe.valid?
               item = Meter.find_by!(amount: probe.amount)""",
        )
        self.assertEqual(report["queries"][0]["inputs"], ["readout"])

    def test_guarded_registration_is_not_an_unconditional_default(self):
        for predicate in (" if enabled?", ", if: :enabled?"):
            report = self.trace(
                f"before_create :reprice{predicate}\ndef reprice; self.amount = low; end",
                "create",
                "item = Meter.create!(amount: params[:original], low: params[:x])",
            )
            self.assertEqual(report["result"], "unknown")
            self.assertIn("original", report["outputs"][0]["inputs"])
