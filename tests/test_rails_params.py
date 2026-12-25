"""Follow one selected attribute through permitted parameters and plain hashes."""

import tempfile
import unittest
from pathlib import Path

from equivalence import trace_rails


class AttributeLookups(unittest.TestCase):
    def trace(self, expression):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        files = {
            "config/routes.rb": "Rails.application.routes.draw { resources :samples }",
            "app/models/sample.rb": "class Sample < ApplicationRecord; end",
            "app/controllers/samples_controller.rb": f"""
              class SamplesController < ApplicationController
                def create
                  attrs = params.require(:sample).permit(:value, :units, details: [:low, :high])
                  plain = {{ value: params[:weight], units: params[:scale] }}
                  row = Sample.create!(value: {expression})
                  render json: {{ value: row.value }}
                end
              end
            """,
        }
        for path, source in files.items():
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(source)
        return trace_rails(root, "POST /samples")

    def test_only_the_selected_value_reaches_the_write_and_response(self):
        for expression, key in (
            ("params.require(:quantity)", "quantity"),
            ("params.require(:sample).require(:value)", "sample.value"),
            ("params.require(:sample).permit(:value).fetch(:value)", "sample.value"),
            ("attrs.fetch(:value)", "sample.value"),
            ('attrs.dig("details", :low)', "sample.details.low"),
            ('attrs.fetch("details")[:high]', "sample.details.high"),
            ("plain.fetch(:value, params[:fallback])", "weight"),
            ('plain.fetch("value", params[:fallback])', "fallback"),
            ("plain.fetch(:missing, params[:fallback])", "fallback"),
            ('plain.merge(extra: 1).fetch("value", params[:fallback])', "fallback"),
            ('plain.except("value").slice(:value).fetch(:value)', "weight"),
            ('attrs.merge(value: params[:replacement]).fetch("value")', "replacement"),
        ):
            with self.subTest(expression=expression):
                report = self.trace(expression)
                self.assertEqual(report["gaps"], [])
                self.assertEqual(report["queries"][0]["inputs"], [key])
                self.assertEqual(list(report["outputs"][0]["paths"]), [key])

    def test_mixed_key_kinds_in_a_plain_hash_merge_are_ambiguous(self):
        report = self.trace(
            'plain.merge({ "value" => params[:replacement] }).fetch(:value)'
        )
        self.assertEqual(report["result"], "unknown")
        self.assertTrue(any("symbol" in gap["reason"] for gap in report["gaps"]))

    def test_permitted_values_may_be_absent(self):
        report = self.trace("attrs.fetch(:value, params[:fallback])")
        self.assertEqual(report["queries"][0]["inputs"], ["fallback", "sample.value"])
        self.assertEqual(report["result"], "unknown")

    def test_nested_parameter_may_come_from_the_fallback(self):
        report = self.trace(
            "params.fetch(:sample, { value: params[:fallback] }).fetch(:value)"
        )
        self.assertEqual(report["result"], "unknown")
        self.assertTrue(any("fallback" in g["reason"] for g in report["gaps"]))
        self.assertEqual(
            set(report["outputs"][0]["paths"]), {"sample.value", "fallback"}
        )

    def test_unresolved_lookups_do_not_inherit_sibling_inputs(self):
        for expression in (
            "attrs.fetch(params[:key])",
            "attrs.dig(:value, :nested)",
            "attrs[:missing]",
            "attrs.fetch(:value) { params[:fallback] }",
        ):
            with self.subTest(expression=expression):
                report = self.trace(expression)
                self.assertEqual(report["result"], "unknown")
                self.assertNotIn("sample.units", report["queries"][0]["inputs"])
