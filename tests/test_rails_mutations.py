"""Check which reads see mutations to a shared Active Record instance."""

import tempfile
import unittest
from pathlib import Path

from equivalence import trace_rails


class RecordMutations(unittest.TestCase):
    def update(self, body, helpers="", *, model="", expected=None):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        files = {
            "config/routes.rb": "Rails.application.routes.draw { resources :samples }",
            "app/models/sample.rb": f"class Sample < ApplicationRecord\n{model}\nend",
            "app/controllers/samples_controller.rb": f"""
              class SamplesController < ApplicationController
                def update
                  row = Sample.find(params[:id])
                  {body}
                end
                private
                {helpers}
              end
            """,
        }
        for path, source in files.items():
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(source)
        report = trace_rails(root, "PATCH /samples/1")
        if expected:
            self.assertEqual(report["result"], expected, report["gaps"])
        return (
            {o["field"]: o for o in report["outputs"]},
            [q["node"] for q in report["queries"]],
        )

    def test_shorthand_keywords_and_json_keys_resolve_the_same_binding(self):
        fields, (read, write) = self.update(
            """
              value = params[:amount]
              row.update!(value:)
              render json: { value:, stored: row.value }
            """,
            expected="traced",
        )
        self.assertEqual(fields["/value"]["inputs"], ["amount"])
        self.assertEqual(fields["/value"]["queries"], [])
        self.assertEqual(fields["/stored"]["inputs"], ["amount", "id"])
        self.assertEqual(fields["/stored"]["queries"], [read, write])

    def test_attribute_alias_shares_writes_in_both_directions(self):
        for column, reader in (("value", "amount"), ("amount", "value")):
            with self.subTest(column=column):
                fields, (_, write) = self.update(
                    f"""
                      row.update!({column}: params[:value])
                      render json: {{ result: row.{reader} }}
                    """,
                    model="alias_attribute :amount, :value",
                    expected="traced",
                )
                self.assertEqual(fields["/result"]["inputs"], ["id", "value"])
                self.assertIn(write, fields["/result"]["paths"]["value"])

    def test_rendered_record_includes_each_updated_column_as_a_candidate(self):
        fields, (read, write) = self.update(
            """
              row.update!(params.expect(sample: [:value, :units]))
              render json: row, status: :ok
            """,
            expected="unknown",
        )
        self.assertEqual(set(fields), {""})
        result = fields[""]
        self.assertEqual(result["inputs"], ["id", "sample.units", "sample.value"])
        self.assertEqual(result["queries"], [read, write])
        for name in ("sample.units", "sample.value"):
            self.assertIn(write, result["paths"][name])

    def test_record_json_tracks_the_latest_write_per_instance(self):
        fields, (read, other, _, write) = self.update(
            """
              separate = Sample.find(params[:id])
              current = row
              row.update!(value: params[:initial])
              row.update!(value: params[:replacement])
              render json: { current: current, earlier: separate }
            """,
            expected="unknown",
        )
        self.assertEqual(fields["/current"]["inputs"], ["id", "replacement"])
        self.assertEqual(fields["/current"]["queries"], [read, write])
        self.assertEqual(fields["/earlier"]["inputs"], ["id"])
        self.assertEqual(fields["/earlier"]["queries"], [other])

    def test_record_json_respects_column_filters(self):
        for options, inputs in (
            ("only: [:value]", ["id", "value"]),
            ("except: :units", ["id", "value"]),
            ("only: %i[units], except: :units", ["id", "units"]),
            ('except: ["value"]', ["id", "units"]),
            ("only: []", ["id"]),
            ("only: selected", ["id"]),
            ("except: %w[units]", ["id", "value"]),
            ("serializer: SampleSerializer", ["id"]),
            ("**options", ["id"]),
        ):
            with self.subTest(options=options):
                fields, (read, write) = self.update(
                    f"""
                      row.update!(value: params[:value], units: params[:units])
                      render json: [row], {options}
                    """,
                    expected="unknown",
                )
                result = fields["/*"]
                self.assertEqual(result["inputs"], inputs)
                self.assertEqual(
                    result["queries"], [read, write] if len(inputs) > 1 else [read]
                )

    def test_record_json_skips_hidden_or_unresolved_columns(self):
        for model, render in (
            ("def as_json(*); {}; end", "row"),
            ("", "{ entry: row }, except: :entry"),
            ("store_accessor :preferences, :value", "row, except: :preferences"),
        ):
            with self.subTest(model=model):
                fields, (read, _) = self.update(
                    f"row.update!(value: params[:value]); render json: {render}",
                    model=model,
                    expected="unknown",
                )
                (result,) = fields.values()
                self.assertEqual(result["inputs"], ["id"])
                self.assertEqual(result["queries"], [read])

    def test_record_json_distinguishes_a_write_guard_from_the_value(self):
        fields, _ = self.update(
            """
              row.update!(value: params[:value]) if params[:change]
              render json: row
            """,
            expected="unknown",
        )
        self.assertEqual(fields[""]["inputs"], ["id", "value"])
        self.assertEqual(fields[""]["guard_inputs"], ["change"])

    def test_direct_column_write_bypasses_custom_setter(self):
        for call, expected in (
            ("update!(value: params[:value])", "unknown"),
            ("update_column(:value, params[:value])", "traced"),
        ):
            with self.subTest(call=call):
                self.update(
                    f"row.{call}; render json: {{ value: row.value }}",
                    model="def value=(input); super(units); end",
                    expected=expected,
                )

    def test_alias_shares_writes_but_separate_lookup_does_not(self):
        fields, (first, second, write) = self.update("""
          separate = Sample.find(params[:id])
          other = row
          other.update!(value: params[:value])
          render json: { current: row.value, earlier: separate.value }
        """)
        self.assertEqual(fields["/earlier"]["queries"], [second])
        self.assertEqual(fields["/earlier"]["inputs"], ["id"])
        self.assertEqual(fields["/current"]["inputs"], ["id", "value"])
        self.assertEqual(fields["/current"]["queries"], [first, write])
        self.assertIn(write, fields["/current"]["paths"]["value"])

    def test_polymorphic_access_keeps_both_keys_without_assuming_the_target(self):
        fields, (_, write) = self.update(
            """
              row.update!(item_id: params[:target], item_type: params[:kind], label: params[:label])
              render json: { value: row.item.name }
            """,
            model="belongs_to :item, polymorphic: true",
            expected="unknown",
        )
        result = fields["/value"]
        self.assertEqual(result["inputs"], ["id", "kind", "target"])
        for key in ("kind", "target"):
            self.assertIn(write, result["paths"][key])
        self.update(
            "render json: { value: row.value }",
            model="belongs_to :item, polymorphic: true",
            expected="traced",
        )

    def test_reload_returns_the_same_record_with_column_writes(self):
        fields, (read, write, refresh) = self.update("""
          row.update!(value: params[:value], label: params[:label])
          current = row.reload
          render json: { amount: current.value, tag: current.label }
        """)
        self.assertEqual(fields["/amount"]["inputs"], ["id", "value"])
        self.assertEqual(fields["/amount"]["queries"], [read, write, refresh])
        self.assertIn(write, fields["/amount"]["paths"]["value"])
        self.assertEqual(fields["/tag"]["inputs"], ["id", "label"])

    def test_presence_shares_writes_without_combining_columns(self):
        fields, (read, write) = self.update(
            """
              original = row.presence
              original.update!(value: params[:amount], label: params[:tag])
              render json: { value: row.presence.value, label: row.label }
            """,
            expected="traced",
        )
        for name, key in (("/value", "amount"), ("/label", "tag")):
            self.assertEqual(set(fields[name]["paths"]), {"id", key})
            self.assertEqual(fields[name]["queries"], [read, write])
            self.assertIn(write, fields[name]["paths"][key])

    def test_presence_keeps_the_latest_write_on_the_original_record(self):
        fields, (_, first, last) = self.update(
            """
              row.update!(value: params[:initial])
              current = row.presence
              row.update!(value: params[:replacement])
              render json: { result: current.value }
            """,
            expected="traced",
        )
        result = fields["/result"]
        self.assertEqual(result["inputs"], ["id", "replacement"])
        self.assertIn(last, result["paths"]["replacement"])
        self.assertNotIn(first, result["queries"])

    def test_explicit_presence_method_wins_over_the_default(self):
        fields, (_, write) = self.update(
            """
              row.update!(value: params[:value], label: params[:label])
              render json: { result: row.presence }
            """,
            model="def presence; label; end",
            expected="traced",
        )
        self.assertEqual(fields["/result"]["inputs"], ["id", "label"])
        self.assertIn(write, fields["/result"]["paths"]["label"])

    def test_custom_presence_predicate_is_not_assumed_true(self):
        for definition in (
            "def present?; enabled; end",
            "delegate :present?, to: :enabled",
        ):
            with self.subTest(definition=definition):
                self.update(
                    "render json: { result: row.presence ? 1 : 0 }",
                    model=definition,
                    expected="unknown",
                )

    def test_presence_preserves_the_identity_of_an_associated_record(self):
        fields, (read, write) = self.update(
            """
              parent = row.parent
              parent.update!(label: params[:name])
              render json: { owner: parent.presence.label, own: row.label }
            """,
            model='belongs_to :parent, class_name: "Sample"',
            expected="traced",
        )
        self.assertEqual(fields["/owner"]["queries"], [read, write])
        self.assertIn(write, fields["/owner"]["paths"]["name"])
        self.assertEqual(fields["/own"]["inputs"], ["id"])

    def test_record_method_wins_over_an_aggregate_with_the_same_name(self):
        fields, (read, write) = self.update(
            """
              row.update!(value: params[:value])
              render json: { amount: row.count }
            """,
            model="def count; value; end",
        )
        self.assertEqual(fields["/amount"]["queries"], [read, write])
        self.assertEqual(fields["/amount"]["inputs"], ["id", "value"])

    def test_conditional_write_only_affects_the_changed_column(self):
        fields, (read, write) = self.update("""
          row.update!(value: params[:value]) if params[:edit]
          render json: { label: row.label, value: row.value }
        """)
        self.assertEqual(fields["/label"]["inputs"], ["id"])
        self.assertEqual(fields["/label"]["queries"], [read])
        self.assertEqual(fields["/value"]["inputs"], ["id", "value"])
        self.assertEqual(fields["/value"]["guard_inputs"], ["edit"])
        self.assertIn(write, fields["/value"]["paths"]["value"])

    def test_helper_mutates_its_argument(self):
        fields, (_, write) = self.update(
            """
              revise(row)
              render json: { value: row.value }
            """,
            """
              def revise(item)
                item.update!(value: params[:replacement])
              end
            """,
        )
        self.assertEqual(fields["/value"]["inputs"], ["id", "replacement"])
        self.assertIn(write, fields["/value"]["paths"]["replacement"])

    def test_short_circuit_preserves_both_possible_writes(self):
        for operator in ("&&", "||", "and", "or", "&&=", "||="):
            with self.subTest(operator=operator):
                fields, (read, initial, optional) = self.update(f"""
                  row.update!(value: params[:initial])
                  edit = params[:edit]
                  edit {operator} row.update!(value: params[:replacement])
                  render json: {{ value: row.value, label: row.label }}
                """)
                self.assertEqual(fields["/label"]["queries"], [read])
                value = fields["/value"]
                self.assertEqual(value["inputs"], ["id", "initial", "replacement"])
                self.assertEqual(value["queries"], [read, initial, optional])
                self.assertEqual(value["guard_inputs"], ["edit"])

    def test_only_a_definite_overwrite_discards_prior_values(self):
        fields, (read, first, optional, last) = self.update("""
          row.update!(value: params[:initial])
          row.update!(value: params[:override]) if params[:edit]
          before = row.value
          row.update!(value: params[:final])
          render json: { before: before, after: row.value }
        """)
        self.assertEqual(fields["/before"]["inputs"], ["id", "initial", "override"])
        self.assertEqual(fields["/before"]["queries"], [read, first, optional])
        self.assertEqual(fields["/after"]["inputs"], ["final", "id"])
        self.assertEqual(fields["/after"]["queries"], [read, last])

    def test_early_helper_exit_preserves_alternative_writes(self):
        fields, (read, first, second) = self.update(
            """
              revise(row)
              render json: { value: row.value, label: row.label }
            """,
            """
              def revise(item)
                return item.update!(value: params[:primary]) if params[:switch]
                item.update!(value: params[:fallback])
              end
            """,
        )
        self.assertEqual(fields["/value"]["inputs"], ["fallback", "id", "primary"])
        self.assertEqual(fields["/value"]["queries"], [read, first, second])
        self.assertEqual(fields["/value"]["guard_inputs"], ["switch"])
        self.assertEqual(fields["/label"]["queries"], [read])
