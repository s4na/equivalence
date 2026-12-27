"""Trace independent inputs and DB calls across controller and view boundaries."""

import json
import tempfile
import unittest
from pathlib import Path

from equivalence import trace_rails
from equivalence.cli import main

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/rails"


def outputs(trace):
    return {o["field"]: o for o in trace["outputs"]}


class SourceTrace(unittest.TestCase):
    def test_collection_scope_and_callback_receiver(self):
        report = trace_rails(EXAMPLE, "GET /stations/:station_id/readings")
        self.assertEqual(report["result"], "traced", report["gaps"])
        lookup, filtering, ordering = report["queries"]
        self.assertEqual(lookup["arguments"]["code"]["inputs"], ["station_id"])
        self.assertEqual(filtering["arguments"]["channel"]["inputs"], ["band"])
        self.assertEqual(filtering["receiver_inputs"], ["station_id"])
        self.assertEqual(ordering["operation"], "order")
        self.assertEqual(
            report["nodes"][filtering["node"]]["file"], "app/models/reading.rb"
        )
        amount = outputs(report)["/*/measurement/amount"]
        self.assertEqual(amount["inputs"], ["band", "station_id"])
        self.assertEqual(
            amount["queries"], [lookup["node"], filtering["node"], ordering["node"]]
        )
        self.assertTrue(
            report["nodes"][amount["node"]]["file"].endswith("/_sample.json.jbuilder")
        )
        self.assertIn("downcase", [n["label"] for n in report["nodes"]])

    def test_implicit_render_and_update_assign_distinct_attributes(self):
        path = "/stations/north/readings/12"
        read = trace_rails(EXAMPLE, "GET " + path)
        write = trace_rails(EXAMPLE, "PATCH " + path)
        self.assertEqual(read["gaps"] + write["gaps"], [])
        self.assertEqual(
            [q["operation"] for q in read["queries"]], ["find_by!", "find"]
        )
        self.assertEqual(
            outputs(read)["/measurement/unit"]["inputs"], ["id", "station_id"]
        )
        update = write["queries"][-1]
        self.assertEqual(update["operation"], "update!")
        self.assertEqual(update["inputs"], ["reading.units", "reading.value"])
        self.assertEqual(update["receiver_inputs"], ["id", "station_id"])
        for key, input_name in [("unit", "units"), ("amount", "value")]:
            row = outputs(write)["/measurement/" + key]
            self.assertEqual(
                row["inputs"], ["id", "reading." + input_name, "station_id"]
            )
            self.assertIn(update["node"], row["queries"])

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.add(
            "config/routes.rb", "Rails.application.routes.draw { resources :samples }"
        )
        self.add("app/models/sample.rb", "class Sample < ApplicationRecord; end")

    def add(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        return path

    def controller(self, code):
        return self.add(
            "app/controllers/samples_controller.rb",
            "raise 'never execute'\nclass SamplesController < ApplicationController\n"
            + code
            + "\nend",
        )

    def trace_filter(self, body, *, parent="ApplicationRecord", source="Sample"):
        self.add("app/models/sample.rb", f"class Sample < {parent}\n{body}\nend")
        self.controller(f"""
          def index
            rows = {source}.matching(params[:code])
            render json: rows.map {{ |row| {{ value: row.value }} }}
          end
        """)
        return trace_rails(self.root, "GET /samples")

    def test_last_direct_definition_selects_the_scope_or_class_method(self):
        scope = "scope :matching, ->(key) { where(code: key) }"
        for method in (
            "def self.matching(_key); all; end",
            "def Sample.matching(_key); all; end",
            "define_singleton_method(:matching) { |_key| all }",
            "class << self; def matching(_key); all; end; end",
            "class << self; define_method(:matching) { |_key| all }; end",
        ):
            for body, operation, inputs in (
                (f"{scope}\n{method}", "all", []),
                (f"{method}\n{scope}", "where", ["code"]),
            ):
                with self.subTest(body=body):
                    report = self.trace_filter(body)
                    self.assertEqual(report["gaps"], [])
                    self.assertEqual(
                        [q["operation"] for q in report["queries"]], [operation]
                    )
                    value = outputs(report)["/*/value"]
                    self.assertEqual(value["inputs"], inputs)
                    self.assertEqual(list(value["paths"]), inputs)
                    self.assertEqual(value["guard_inputs"], inputs)

    def test_child_method_replaces_an_inherited_scope_on_a_relation(self):
        self.add(
            "app/models/base_sample.rb",
            """
          class BaseSample < ApplicationRecord
            scope :matching, ->(key) { where(discarded: key) }
          end
        """,
        )
        report = self.trace_filter(
            "def self.matching(key); where(code: key); end",
            parent="BaseSample",
            source="Sample.where(group: params[:group])",
        )
        self.assertEqual(report["gaps"], [])
        self.assertEqual(list(report["queries"][-1]["arguments"]), ["code"])
        self.assertEqual(outputs(report)["/*/value"]["inputs"], ["code", "group"])

    def test_included_scopes_are_installed_at_the_include_site(self):
        self.add(
            "app/models/concerns/filtered.rb",
            """
          module Filtered
            extend ActiveSupport::Concern
            included do
              scope :matching, ->(key) { where(code: key) }
            end
            class_methods do
              def matching(_key); all; end
            end
          end
        """,
        )
        self.add(
            "app/models/concerns/independent.rb",
            """
          module Independent
            def self.matching(_key); all; end
          end
        """,
        )
        method = "def self.matching(_key); all; end"
        for body, inputs in (
            ("include Filtered", ["code"]),
            ("include Filtered\ninclude Independent", ["code"]),
            (method + "\ninclude Filtered", ["code"]),
            ("include Filtered\n" + method, []),
        ):
            with self.subTest(body=body):
                report = self.trace_filter(body)
                self.assertEqual(report["gaps"], [])
                self.assertEqual(outputs(report)["/*/value"]["inputs"], inputs)

    def test_conditional_override_prevents_a_definite_trace(self):
        for override in (
            "scope :matching, ->(key) { all } if enabled?",
            "def self.matching(key); all; end if enabled?",
        ):
            with self.subTest(override=override):
                report = self.trace_filter(
                    "scope :matching, ->(key) { where(code: key) }\n" + override
                )
                self.assertEqual(report["result"], "unknown")

    def test_unresolved_scope_does_not_fall_back_to_an_earlier_method(self):
        report = self.trace_filter("""
          def self.matching(key); where(old: key); end
          self.scope :matching, build_filter
        """)
        self.assertEqual(report["result"], "unknown")
        self.assertFalse(any(q["operation"] == "where" for q in report["queries"]))
        self.assertTrue(any("named scope" in g["reason"] for g in report["gaps"]))

    def test_inline_json_keeps_independent_predicates_and_unrelated_reads_apart(self):
        self.add(
            "app/models/sample.rb",
            """
          class Sample < ApplicationRecord
            enum :mode, %w[fixed mobile].index_by(&:itself)
            scope :between, ->(a,b) { where(low: a, high: b) }
          end
        """,
        )
        self.controller("""
          def index
            unused = Sample.find(params[:ignored])
            items = Sample.mobile.between(bound(:unused, params.dig(:range,:from)), params[:max])
            render json: { group: {rows: items.map { |s| { qty: s.volume } }}, echo: params[:label] }
          end
          private
          def bound(_key, number)
            number.to_i
          end
        """)
        self.add("app/models/unrelated.rb", "def broken(")
        report = trace_rails(self.root, "/samples")
        self.assertEqual(report["gaps"], [])
        unused, mode, bounds = report["queries"]
        self.assertEqual(mode["enum"], {"mode": "mobile"})
        self.assertEqual(bounds["arguments"]["low"]["inputs"], ["range.from"])
        self.assertEqual(bounds["arguments"]["high"]["inputs"], ["max"])
        rows = outputs(report)["/group/rows/*/qty"]
        self.assertEqual(rows["inputs"], ["max", "range.from"])
        self.assertNotIn(unused["node"], rows["queries"])
        self.assertEqual(outputs(report)["/echo"]["queries"], [])
        self.assertEqual(outputs(report)["/echo"]["paths"], {})
        self.assertEqual(set(rows["paths"]), {"range.from", "max"})
        self.assertEqual(outputs(report)["/echo"]["inputs"], ["label"])

    def test_allowlist_merge_and_exception_path(self):
        self.controller("""
            FIELDS = %i[name rate internal].freeze
            def create
              item = Sample.create!(params.require(:sample).permit(*FIELDS).except(:internal).merge(rate: params[:fixed]))
              respond_to do |fmt|
                fmt.html { render :edit }
                fmt.json { render json: { name: item.name, cost: item.rate }, status: :created }
              end
            rescue StandardError
              head :bad_request
            end
        """)
        r = trace_rails(self.root, "POST /samples")
        self.assertEqual(r["result"], "unknown")
        self.assertEqual(r["queries"][0]["inputs"], ["fixed", "sample.name"])
        self.assertEqual(outputs(r)["/name"]["inputs"], ["sample.name"])
        self.assertEqual(outputs(r)["/cost"]["inputs"], ["fixed"])
        self.assertNotIn("edit", str(r["gaps"]))

    def test_external_helper_requires_explicit_assumption(self):
        self.controller("def index; paginate Sample.where(tag: params[:label]); end")
        self.add(
            "app/views/samples/index.json.jbuilder", "json.array! @batch.rows, :tag"
        )
        plain = trace_rails(self.root, "/samples")
        self.assertEqual(plain["result"], "unknown")
        self.assertEqual(outputs(plain)["/*/tag"]["queries"], [])
        traced = trace_rails(self.root, "/samples", assigns={"paginate": "@batch"})
        self.assertEqual(traced["result"], "unknown")
        self.assertEqual(outputs(traced)["/*/tag"]["inputs"], ["label"])
        self.assertEqual(traced["assumed_assignments"], {"paginate": "@batch"})

    def test_pagination_requires_a_locked_library_and_respects_local_methods(self):
        helper = "set_page_and_extract_portion_from"
        action = f"def index; {helper} Sample.where(zone: params[:area]); end"
        self.controller(action)
        self.add(
            "app/views/samples/index.json.jbuilder", "json.array! @page.records, :zone"
        )

        def response():
            return outputs(trace_rails(self.root, "/samples"))["/*/zone"]

        self.assertEqual(response()["queries"], [])
        lock = self.add(
            "Gemfile.lock", "GEM\n  specs:\n    geared_pagination (1.0.0)\n"
        )
        report = trace_rails(self.root, "/samples")
        self.assertEqual(report["result"], "unknown")
        self.assertEqual(report["assumed_assignments"], {helper: "@page"})
        self.assertIn("area", outputs(report)["/*/zone"]["paths"])
        self.controller(
            action
            + f"\ndef {helper}(rows); @page = Sample.where(kind: params[:other]); end"
        )
        self.assertEqual(response()["inputs"], ["other"])
        self.controller(action)
        lock.rename(self.root / "target")
        lock.symlink_to("target")
        self.assertEqual(response()["queries"], [])

    def test_partial_response_reads_saved_record_through_a_local(self):
        self.controller("""
          def create
            sample = Sample.new(rate: params[:speed], size: params[:length])
            if sample.save
              render partial: "meter", locals: { unit: sample }, status: :created
            else
              head :unprocessable_entity
            end
          end
        """)
        self.add("app/views/samples/_meter.json.jbuilder", "json.velocity unit.rate")
        report = trace_rails(self.root, "POST /samples")
        reading = outputs(report)["/velocity"]
        self.assertEqual(reading["inputs"], ["speed"])
        self.assertIn(report["queries"][0]["node"], reading["paths"]["speed"])

    def test_nested_fields_do_not_bypass_parent_exclusions(self):
        self.controller("""
          def update
            attributes = params.expect(sample: [:value, notes: [:value]]).except(:notes)
            record = Sample.find(params[:id])
            record.update!(attributes)
            render json: { measure: record.value, code: record.id }
          end
        """)
        report = trace_rails(self.root, "PATCH /samples/7")
        self.assertEqual(report["queries"][-1]["inputs"], ["sample.value"])
        result = outputs(report)
        self.assertEqual(set(result["/measure"]["paths"]), {"id", "sample.value"})
        self.assertEqual(set(result["/code"]["paths"]), {"id"})

    def test_conditional_exit_keeps_implicit_json_on_success(self):
        self.controller("""
          def show
            @row=Sample.find(params[:id])
            head :forbidden unless params[:authorized]
          end
        """)
        self.add("app/views/samples/show.json.jbuilder", "json.qty @row.volume")
        row = outputs(trace_rails(self.root, "/samples/7"))["/qty"]
        self.assertEqual(row["inputs"], ["id"])
        self.assertEqual(row["guard_inputs"], ["authorized"])

    def test_nested_response_guards_reach_only_the_implicit_view(self):
        self.controller("""
          def show
            @row = Sample.find(params[:id])
            if params[:preview]
              render json: { excerpt: @row.label } if params[:short]
            else
              head :forbidden
            end
          end
        """)
        self.add("app/views/samples/show.json.jbuilder", "json.qty @row.volume")
        fields = outputs(trace_rails(self.root, "/samples/7"))
        self.assertEqual(fields["/qty"]["guard_inputs"], ["preview", "short"])
        self.assertEqual(fields["/excerpt"]["guard_inputs"], ["preview", "short"])
        self.assertEqual(fields["/qty"]["inputs"], ["id"])

    def test_dynamic_or_inaccessible_source_leaves_gaps(self):
        controller = self.controller(
            "def index; render json: Sample.find(params[key]); end"
        )
        self.assertEqual(trace_rails(self.root, "/samples")["result"], "unknown")
        target = controller.rename(self.root / "outside.rb")
        controller.symlink_to(target)
        self.assertFalse(trace_rails(self.root, "/samples")["queries"])
        controller.unlink()
        self.controller("def show; helper; end; def helper; helper; end")
        self.assertEqual(trace_rails(self.root, "GET /samples/1")["result"], "unknown")

    def test_callback_guards_follow_the_chain_to_explicit_render(self):
        self.controller("""
          before_action :authorize, :load_row
          def show
            render json: { amount: @row.volume }
          end
          private
          def authorize
            head :forbidden unless params[:allowed]
          end
          def load_row
            @row = Sample.find(params[:id])
            head :no_content if params[:hide]
          end
        """)
        report = trace_rails(self.root, "GET /samples/1")
        amount = outputs(report)["/amount"]
        self.assertEqual(amount["inputs"], ["id"])
        self.assertEqual(amount["guard_inputs"], ["allowed", "hide"])
        query = report["nodes"][report["queries"][0]["node"]]
        self.assertTrue(query["guards"])

    def test_explicit_self_callback_and_named_skips_select_the_action(self):
        self.controller("""
          self.before_action :deny
          self.skip_before_action :deny, only: :show
          def index
            render json: { count: Sample.where(kind: params[:type]).count }
          end
          def show
            render json: { amount: Sample.find(params[:id]).volume }
          end
          private
          def deny
            head :forbidden
          end
        """)
        denied = trace_rails(self.root, "GET /samples")
        self.assertEqual(denied["queries"], [])
        self.assertEqual(denied["outputs"], [])
        read = trace_rails(self.root, "GET /samples/1")
        self.assertEqual(read["result"], "traced", read["gaps"])
        self.assertEqual(outputs(read)["/amount"]["inputs"], ["id"])

    def test_unconditional_callback_response_stops_the_action(self):
        self.controller("""
          before_action :deny
          def show
            render json: { amount: Sample.find(params[:id]).volume }
          end
          def deny
            head :forbidden
          end
        """)
        report = trace_rails(self.root, "GET /samples/1")
        self.assertEqual(report["outputs"], [])
        self.assertEqual(report["queries"], [])

    def test_ruby_filter_and_sort_keys_are_not_database_predicates(self):
        self.controller("""
          def index
            rows = Sample.where(tag: params[:tag])
            visible = rows.select { |r| r.volume > params[:minimum].to_i }
            sorted = visible.sort_by { |r| params[:reverse] ? -r.volume : r.volume }
            render json: { hits: sorted.map { |r| { id: r.id } } }
          end
        """)
        report = trace_rails(self.root, "/samples")
        row = outputs(report)["/hits/*/id"]
        self.assertEqual(row["inputs"], ["tag"])
        self.assertEqual(row["guard_inputs"], ["minimum", "reverse", "tag"])
        self.assertEqual(list(row["paths"]), ["tag"])
        self.assertEqual([q["operation"] for q in report["queries"]], ["where"])

    def test_block_assignments_reach_captured_bindings_but_not_shadowed_locals(self):
        self.controller("""
          def index
            total = 0
            latest = params[:default]
            tag = params[:tag]
            rows = Sample.where(group: params[:group])
            rows.each do |row|
              total += row.volume
              latest = row.value
            end
            rows.each { |tag| tag = params[:ignored] }
            render json: { total: total, latest: latest, tag: tag }
          end
        """)
        fields = outputs(trace_rails(self.root, "GET /samples"))
        self.assertEqual(fields["/total"]["inputs"], ["group"])
        self.assertIn("group", fields["/total"]["paths"])
        self.assertEqual(fields["/latest"]["inputs"], ["default", "group"])
        self.assertEqual(fields["/tag"]["inputs"], ["tag"])

    def test_tap_runs_once_and_empty_literal_does_not_run_each(self):
        self.controller("""
          def show
            result = params[:stale]
            Sample.find(params[:id]).tap { |row| result = row.value }
            [].each { |n| result = params[:ignored] }
            render json: { result: result }
          end
        """)
        fields = outputs(trace_rails(self.root, "GET /samples/1"))
        self.assertEqual(fields["/result"]["inputs"], ["id"])

    def test_reduction_keeps_the_seed_when_a_query_can_be_empty(self):
        self.controller("""
          def index
            rows = Sample.where(group: params[:group])
            latest = rows.reduce(params[:initial]) { |_, row| row.value }
            empty = [].inject(params[:fallback]) { |_, row| params[:unused] }
            render json: { latest: latest, empty: empty }
          end
        """)
        fields = outputs(trace_rails(self.root, "GET /samples"))
        self.assertEqual(fields["/latest"]["inputs"], ["group", "initial"])
        self.assertEqual(fields["/latest"]["guard_inputs"], ["group"])
        self.assertEqual(set(fields["/latest"]["paths"]), {"group"})
        self.assertEqual(fields["/empty"]["inputs"], ["fallback"])
        self.assertEqual(fields["/empty"]["queries"], [])

    def test_dynamic_group_keys_do_not_replace_the_grouped_records(self):
        self.controller("""
          def index
            rows = Sample.where(group: params[:group])
            render json: rows.group_by { |row| params[:bucket] }
          end
        """)
        report = trace_rails(self.root, "GET /samples")
        self.assertEqual(report["result"], "unknown")
        grouped = report["outputs"][0]
        self.assertEqual(grouped["inputs"], ["group"])
        self.assertEqual(grouped["guard_inputs"], ["bucket"])
        self.assertIn("group", grouped["paths"])

    def test_direct_column_updates_keep_only_the_last_value_of_each_field(self):
        self.controller("""
          def update
            row=Sample.find(params[:id])
            row.update_columns(score: params[:points], rank: params[:position])
            row.update_column(:rank, params[:override])
            render json: { final: row.rank, score: row.score, label: row.label }
          end
        """)
        report = trace_rails(self.root, "PATCH /samples/7")
        self.assertEqual(report["gaps"], [])
        fields = outputs(report)
        for field, key in (("/final", "override"), ("/score", "points")):
            self.assertEqual(fields[field]["inputs"], ["id", key])
            self.assertEqual(set(fields[field]["paths"]), {"id", key})
        self.assertEqual(fields["/label"]["inputs"], ["id"])
        self.assertEqual(report["queries"][-1]["receiver_inputs"], ["id"])
        self.assertEqual(
            report["queries"][-1]["arguments"]["rank"]["inputs"], ["override"]
        )

    def test_dynamic_column_is_not_a_known_assignment(self):
        self.controller("""
          def update
            row=Sample.find(params[:id])
            row.update_column(params[:column],params[:score])
            render json: { label: row.label }
          end
        """)
        self.assertEqual(
            trace_rails(self.root, "PATCH /samples/1")["result"], "unknown"
        )

    def test_model_callback_gaps_follow_the_operation(self):
        self.add(
            "app/models/sample.rb",
            """
          class Sample < ApplicationRecord
            before_save :normalize, if: :enabled?
            def normalize
              self.value = units
            end
          end
        """,
        )
        for operation, status in (
            ("row.update!(value: params[:value], units: params[:units])", "unknown"),
            ("row.update_column(:value, params[:value])", "traced"),
        ):
            with self.subTest(operation=operation):
                self.controller(f"""
                  def update
                    row = Sample.find(params[:id])
                    {operation}
                    render json: {{ value: row.value }}
                  end
                """)
                report = trace_rails(self.root, "PATCH /samples/1")
                self.assertEqual(report["result"], status)
                self.assertIn("value", outputs(report)["/value"]["paths"])
                if status == "unknown":
                    self.assertEqual(report["gaps"][0]["file"], "app/models/sample.rb")

    def test_cli_mixed_results_preserve_locations_and_escape_labels(self):
        self.controller("""def show
          render json: { "<div>" => Sample.find(params[:id]).value }
        end""")
        data = self.root / "report.json"
        page = self.root / "index.html"
        code = main(
            [
                "trace-rails",
                "--root",
                str(self.root),
                "--endpoint",
                "GET /samples/4",
                "--endpoint",
                "POST /missing",
                "--json",
                str(data),
                "--html",
                str(page),
            ]
        )
        self.assertEqual(code, 2)
        found, missing = json.loads(data.read_text())["endpoints"]
        self.assertEqual(found["result"], "traced")
        self.assertEqual(missing["result"], "unknown")
        self.assertNotIn(str(self.root), data.read_text())
        self.assertIn("&lt;div&gt;", page.read_text())
        self.assertNotIn("<div>", page.read_text())

    def test_conditional_helper_exit_keeps_both_values_and_guard(self):
        self.controller("""
          def show
            row = Sample.find(resolve_key)
            render json: { name: row.name }
          end
          private
          def resolve_key
            return params[:preferred] if params[:enabled]
            params[:fallback]
          end
        """)
        report = trace_rails(self.root, "GET /samples/1")
        self.assertEqual(report["queries"][0]["inputs"], ["fallback", "preferred"])
        self.assertEqual(outputs(report)["/name"]["guard_inputs"], ["enabled"])

    def test_all_arms_return_without_reaching_the_next_lookup(self):
        self.controller("""
          def show
            row = choose
            render json: { name: row.name, echo: params[:label] }
          end
          private
          def choose
            if params[:switch]
              return Sample.find(params[:first])
            else
              return Sample.find(params[:second])
            end
            Sample.find(params[:unreachable])
          end
        """)
        report = trace_rails(self.root, "GET /samples/1")
        self.assertEqual(len(report["queries"]), 2)
        fields = outputs(report)
        self.assertEqual(fields["/name"]["inputs"], ["first", "second"])
        self.assertEqual(fields["/name"]["guard_inputs"], ["switch"])
        self.assertEqual(fields["/echo"]["guard_inputs"], [])

    def test_assigned_records_survive_helper_early_exits(self):
        self.controller("""
          def show
            load_row
            render json: { value: @row.value, echo: params[:echo] }
          end
          def load_row
            @row = Sample.find(params[:primary])
            return if params[:preferred]
            @row = Sample.find(params[:fallback])
          end
        """)
        fields = outputs(trace_rails(self.root, "GET /samples/1"))
        self.assertEqual(set(fields["/value"]["paths"]), {"primary", "fallback"})
        self.assertEqual(fields["/value"]["guard_inputs"], ["preferred"])
        self.assertEqual(fields["/echo"]["guard_inputs"], [])

    def test_query_controls_mapped_field_presence_independently_of_value(self):
        self.controller("""
          def index
            rows = Sample.where(group: params[:group])
            labels = rows.collect { |_| { text: params[:label] } }
            render json: { labels: labels, echo: params[:label] }
          end
        """)
        fields = outputs(trace_rails(self.root, "GET /samples"))
        label = fields["/labels/*/text"]
        self.assertEqual(label["inputs"], ["label"])
        self.assertEqual(label["guard_inputs"], ["group"])
        self.assertEqual(label["paths"], {})
        self.assertEqual(fields["/echo"]["guard_inputs"], [])

    def test_predicate_keeps_an_update_that_calls_an_attributes_helper(self):
        self.controller("""
          def update
            row = Sample.find(params[:id])
            if row.update(attributes)
              render json: { value: row.value }
            else
              head :unprocessable_entity
            end
          end
          def attributes
            { value: params[:value] }
          end
        """)
        fields = outputs(trace_rails(self.root, "PATCH /samples/1"))
        self.assertEqual(set(fields["/value"]["paths"]), {"id", "value"})

    def test_write_through_a_choice_of_records_is_ambiguous(self):
        self.controller("""
          def update
            row = Sample.find(params[:id])
            other = Sample.find(params[:other])
            chosen = params[:choose] ? row : other
            chosen.update!(value: params[:value])
            render json: { value: row.value }
          end
        """)
        report = trace_rails(self.root, "PATCH /samples/1")
        self.assertEqual(report["result"], "unknown")
        self.assertTrue(any("origin" in g["reason"] for g in report["gaps"]))

    def test_collection_writes_during_rendering_are_not_definite(self):
        self.controller("""
          def update
            @row = Sample.find(params[:id])
            @others = Sample.where(group: params[:group])
          end
        """)
        self.add(
            "app/views/samples/update.json.jbuilder",
            """
          json.items @others do |item|
            changed = @row.update!(value: params[:replacement])
          end
          json.value @row.value
        """,
        )
        report = trace_rails(self.root, "PATCH /samples/1")
        self.assertEqual(report["result"], "unknown")
        self.assertTrue(any("rendering" in g["reason"] for g in report["gaps"]))

    def test_optional_template_write_preserves_both_column_sources(self):
        self.controller("""
          def update
            @row = Sample.find(params[:id])
            @row.update!(value: params[:initial])
          end
        """)
        self.add(
            "app/views/samples/update.json.jbuilder",
            """
          if params[:edit]
            changed = @row.update!(value: params[:replacement])
          end
          json.value @row.value
        """,
        )
        report = trace_rails(self.root, "PATCH /samples/1")
        value = outputs(report)["/value"]
        self.assertEqual(value["guard_inputs"], ["edit"])
        for i, key in enumerate(("initial", "replacement"), start=1):
            self.assertIn(report["queries"][i]["node"], value["paths"][key])

    def test_jbuilder_collection_guards_survive_independent_values(self):
        self.controller("def index; @rows = Sample.where(group: params[:group]); end")
        self.add(
            "app/models/sample.rb",
            """
          class Sample < ApplicationRecord
            def caption
              "fixed"
            end
          end
        """,
        )
        self.add(
            "app/views/samples/index.json.jbuilder",
            """
          json.labels @rows do |row|
            json.text params[:label]
          end
          json.partial! "piece", collection: @rows
          json.captions do
            json.array! @rows, :caption
          end
          json.echo params[:label]
        """,
        )
        self.add("app/views/samples/_piece.json.jbuilder", "json.text params[:label]")
        fields = outputs(trace_rails(self.root, "GET /samples"))
        for key in ("/labels/*/text", "/*/text"):
            self.assertEqual(fields[key]["guard_inputs"], ["group"])
            self.assertEqual(fields[key]["inputs"], ["label"])
        self.assertEqual(fields["/captions/*/caption"]["guard_inputs"], ["group"])
        self.assertEqual(fields["/captions/*/caption"]["inputs"], [])
        self.assertEqual(fields["/echo"]["guard_inputs"], [])

    def test_case_guards_are_evaluated_in_order_in_templates_and_controllers(self):
        self.controller("""
          def show
            @row=Sample.find(params[:id])
            case @row.kind
            when params[:small], params[:medium] then render json: { count: @row.counted }
            else render :show
            end
          end
        """)
        self.add(
            "app/views/samples/show.json.jbuilder",
            """
          case
          when params[:active] then json.value @row.volume
          when params[:other] then json.alternative @row.volume
          end
        """,
        )
        fields = outputs(trace_rails(self.root, "GET /samples/1"))
        self.assertEqual(fields["/count"]["guard_inputs"], ["id", "medium", "small"])
        self.assertEqual(
            fields["/value"]["guard_inputs"], ["active", "id", "medium", "small"]
        )
        self.assertEqual(
            fields["/alternative"]["guard_inputs"],
            ["active", "id", "medium", "other", "small"],
        )

    def test_local_and_returned_hashes_keep_their_individual_json_paths(self):
        self.controller("""
          def index
            payload = envelope(Sample.find(params[:id]))
            render json: payload
          end
          private
          def envelope(row)
            details = { "x/y" => row.volume }
            { measurement: details, echo: params[:label] }
          end
        """)
        fields = outputs(trace_rails(self.root, "GET /samples"))
        self.assertEqual(set(fields), {"/measurement/x~1y", "/echo"})
        self.assertEqual(fields["/echo"]["inputs"], ["label"])
        self.assertEqual(fields["/echo"]["paths"], {})
        self.assertEqual(fields["/measurement/x~1y"]["inputs"], ["id"])

    def test_mapped_hash_keeps_collection_path_and_filter_guard(self):
        self.controller("""
          def index
            rows = Sample.where(band: params[:band])
            items = rows.map { |s| { amount: s.volume, echo: params[:label] } }
            kept = items.select { |h| h[:amount] > params[:min].to_i }
            render json: { readings: kept, other: params[:other] }
          end
        """)
        fields = outputs(trace_rails(self.root, "GET /samples"))
        amount = fields["/readings/*/amount"]
        self.assertEqual(amount["inputs"], ["band"])
        self.assertIn("band", amount["paths"])
        self.assertEqual(amount["guard_inputs"], ["band", "min"])
        echo = fields["/readings/*/echo"]
        self.assertEqual(echo["inputs"], ["label"])
        self.assertEqual(echo["queries"], [])
        self.assertEqual(echo["guard_inputs"], ["band", "min"])
        self.assertEqual(fields["/other"]["guard_inputs"], [])

    def test_template_expands_a_hash_assigned_in_the_controller(self):
        self.controller("""
          def show
            @details = { value: Sample.find(params[:id]).volume, tag: params[:tag] }
          end
        """)
        self.add("app/views/samples/show.json.jbuilder", "json.details @details")
        fields = outputs(trace_rails(self.root, "GET /samples/1"))
        self.assertIn("id", fields["/details/value"]["paths"])
        self.assertEqual(fields["/details/tag"]["inputs"], ["tag"])
        self.assertFalse(fields["/details/tag"]["paths"])

    def test_literal_arrays_keep_json_paths_and_separate_inputs(self):
        for source in (
            "render json: [{ amount: row.volume, echo: params[:label] }]",
            "parts = [{ amount: row.volume }, { echo: params[:label] }]; render json: parts",
        ):
            with self.subTest(source=source):
                self.controller(
                    f"def show; row = Sample.find(params[:id]); {source}; end"
                )
                report = trace_rails(self.root, "GET /samples/1")
                self.assertEqual(report["gaps"], [])
                fields = outputs(report)
                self.assertEqual(set(fields), {"/*/amount", "/*/echo"})
                self.assertEqual(fields["/*/amount"]["inputs"], ["id"])
                self.assertIn("id", fields["/*/amount"]["paths"])
                self.assertEqual(fields["/*/echo"]["inputs"], ["label"])
                self.assertFalse(fields["/*/echo"]["queries"])

    def test_jbuilder_extraction_resolves_model_getters_and_nested_values(self):
        self.add(
            "app/models/sample.rb",
            """
            class Sample < ApplicationRecord
              scope :value, -> { where(value: 10) }
              def amount
                value
              end
              def details
                { unit: units }
              end
            end
            """,
        )
        self.controller("""
          def create
            @row = Sample.create!(value: params[:value], units: params[:units])
          end
        """)
        self.add(
            "app/views/samples/create.json.jbuilder",
            """
          json.extract! @row, :amount, :details, :value
          json.direct @row.amount
        """,
        )
        report = trace_rails(self.root, "POST /samples")
        fields = outputs(report)
        self.assertEqual(report["gaps"], [])
        self.assertEqual([q["operation"] for q in report["queries"]], ["create!"])
        self.assertEqual(fields["/value"]["inputs"], ["value"])
        self.assertEqual(fields["/amount"]["inputs"], ["value"])
        self.assertEqual(fields["/amount"]["queries"], fields["/direct"]["queries"])
        self.assertEqual(fields["/details/unit"]["inputs"], ["units"])

    def test_record_index_and_read_attribute_select_only_the_updated_column(self):
        self.controller("""
          def update
            row = Sample.find(params[:id])
            row.update!(value: params[:value], units: params[:units])
            render json: { quantity: row[:value], unit: row.read_attribute("units"), label: row[:label] }
          end
        """)
        report = trace_rails(self.root, "PATCH /samples/1")
        fields = outputs(report)
        self.assertEqual(set(fields["/quantity"]["paths"]), {"id", "value"})
        self.assertEqual(set(fields["/unit"]["paths"]), {"id", "units"})
        self.assertEqual(set(fields["/label"]["paths"]), {"id"})
        self.assertFalse(report["gaps"])

    def test_array_append_via_an_alias_retains_known_json_leaves(self):
        self.controller("""
          def show
            row = Sample.find(params[:id])
            items = []
            other = items
            other << { amount: row.value }
            render json: { items: items, echo: params[:label] }
          end
        """)
        report = trace_rails(self.root, "GET /samples/1")
        fields = outputs(report)
        self.assertEqual(set(fields["/items/*/amount"]["paths"]), {"id"})
        self.assertEqual(fields["/echo"]["queries"], [])
        self.assertEqual(report["result"], "unknown")

    def test_owner_scoped_association_uses_the_updated_attribute(self):
        self.add(
            "app/models/sensor.rb",
            """
          class Sensor < ApplicationRecord
            has_many :samples, ->(owner) { where(region: owner.region) }
          end
        """,
        )
        self.controller("""
          def update
            sensor = Sensor.find(params[:id])
            sensor.update!(region: params[:area], label: params[:title])
            render json: sensor.samples.map { |sample| { amount: sample.value } }
          end
        """)
        report = trace_rails(self.root, "PATCH /samples/1")
        self.assertEqual(report["gaps"], [])
        query = report["queries"][-1]
        self.assertEqual((query["model"], query["operation"]), ("Sample", "where"))
        self.assertEqual(query["arguments"]["region"]["inputs"], ["area", "id"])
        self.assertEqual(set(outputs(report)["/*/amount"]["paths"]), {"id", "area"})

    def test_dynamic_association_scope_is_not_silently_ignored(self):
        self.add(
            "app/models/sensor.rb",
            """
          class Sensor < ApplicationRecord
            has_many :samples, filter_for(:recent)
          end
        """,
        )
        self.controller("""
          def show
            sensor = Sensor.find(params[:id])
            render json: sensor.samples.map { |sample| { amount: sample.value } }
          end
        """)
        self.assertEqual(trace_rails(self.root, "GET /samples/1")["result"], "unknown")

    def test_bulk_update_candidates_do_not_claim_observed_record_state(self):
        self.controller("""
          def update
            rows = Sample.where(group: params[:group])
            rows.update_all(value: params[:value])
            render json: rows.map { |r| { amount: r.value, label: r.label } }
          end
        """)
        report = trace_rails(self.root, "PATCH /samples/1")
        self.assertEqual(report["result"], "unknown")
        fields = outputs(report)
        self.assertIn(
            report["queries"][-1]["node"], fields["/*/amount"]["paths"]["value"]
        )
        self.assertEqual(fields["/*/label"]["inputs"], ["group"])

    def test_interpolated_regexp_controls_membership_in_a_filtered_response(self):
        self.controller("""
          def index
            rows = Sample.all.select { |s| s.label =~ /prefix#{params[:pattern]}/ }
            render json: rows.map { |s| { amount: s.value } }
          end
        """)
        amount = outputs(trace_rails(self.root, "GET /samples"))["/*/amount"]
        self.assertEqual(amount["guard_inputs"], ["pattern"])
        self.assertEqual(amount["inputs"], [])

    def test_belongs_to_uses_only_the_assigned_foreign_key(self):
        for options, column in (
            ("", "sensor_id"),
            (", foreign_key: :device_id", "device_id"),
        ):
            with self.subTest(column=column):
                self.add(
                    "app/models/sample.rb",
                    f"class Sample < ApplicationRecord; belongs_to :sensor{options}; end",
                )
                self.add(
                    "app/models/sensor.rb", "class Sensor < ApplicationRecord; end"
                )
                self.controller(f"""
                  def update
                    row = Sample.find(params[:id])
                    row.update!({column}: params[:target], value: params[:value])
                    render json: {{ label: row.sensor.label }}
                  end
                """)
                report = trace_rails(self.root, "PATCH /samples/1")
                label = outputs(report)["/label"]
                self.assertEqual(set(label["paths"]), {"id", "target"})
                self.assertIn(report["queries"][-1]["node"], label["paths"]["target"])

    def test_hash_merge_with_a_conflict_block_does_not_assume_last_value_wins(self):
        self.controller("""
          def create
            old = { value: params[:original] }
            attrs = old.merge({ value: params[:replacement] }) { |key, prior, incoming| prior }
            row = Sample.create!(attrs)
            render json: { value: row.value }
          end
        """)
        report = trace_rails(self.root, "POST /samples")
        self.assertEqual(report["result"], "unknown")
        self.assertTrue(any("merge" in gap["reason"] for gap in report["gaps"]))

    def test_delegated_reader_follows_the_updated_association_key(self):
        self.add("app/models/sensor.rb", "class Sensor < ApplicationRecord; end")
        self.add(
            "app/models/sample.rb",
            """
          class Sample < ApplicationRecord
            belongs_to :sensor
            delegate :code, :count, to: :sensor
            delegate :name, to: :sensor, prefix: true
          end
        """,
        )
        self.controller("""
          def update
            row = Sample.find(params[:id])
            row.update!(sensor_id: params[:sensor_id], value: params[:unrelated])
            render json: { code: row.code, name: row.sensor_name, count: row.count, total: Sample.count }
          end
        """)
        report = trace_rails(self.root, "PATCH /samples/1")
        self.assertEqual(report["gaps"], [])
        self.assertEqual(
            [q["operation"] for q in report["queries"]], ["find", "update!", "count"]
        )
        self.assertEqual(outputs(report)["/total"]["inputs"], [])
        for key in ("/code", "/name", "/count"):
            field = outputs(report)[key]
            self.assertEqual(set(field["paths"]), {"id", "sensor_id"})
            self.assertIn(report["queries"][1]["node"], field["queries"])

    def test_custom_association_getter_takes_precedence(self):
        self.add("app/models/sensor.rb", "class Sensor < ApplicationRecord; end")
        self.add(
            "app/models/sample.rb",
            """
          class Sample < ApplicationRecord
            belongs_to :sensor
            def sensor
              Sensor.find_by!(code: region)
            end
          end
        """,
        )
        self.controller("""
          def update
            row = Sample.find(params[:id])
            row.update!(region: params[:region], sensor_id: params[:unused])
            render json: { code: row.sensor.code }
          end
        """)
        report = trace_rails(self.root, "PATCH /samples/1")
        self.assertEqual(report["queries"][-1]["operation"], "find_by!")
        self.assertEqual(set(outputs(report)["/code"]["paths"]), {"id", "region"})

    def test_through_association_retains_intermediate_scope_as_a_candidate(self):
        self.add("app/models/batch.rb", "class Batch < ApplicationRecord; end")
        self.add(
            "app/models/sensor.rb",
            """
          class Sensor < ApplicationRecord
            has_many :batches, ->(sensor) { where(region: sensor.region) }
            has_many :samples, through: :batches
          end
        """,
        )
        self.controller("""
          def update
            owner = Sensor.find(params[:id])
            owner.update!(region: params[:region])
            render json: owner.samples.map { |s| { amount: s.value } }
          end
        """)
        report = trace_rails(self.root, "PATCH /samples/1")
        self.assertEqual(report["result"], "unknown")
        self.assertIn("region", outputs(report)["/*/amount"]["paths"])
        self.assertEqual(report["queries"][-1]["model"], "Batch")

    def test_split_returns_an_array_with_the_separator_as_an_input(self):
        self.controller("""
          def show
            row = Sample.find(params[:id])
            render json: { parts: row.value.split(params[:separator]) }
          end
        """)
        report = trace_rails(self.root, "GET /samples/1")
        parts = outputs(report)["/parts/*"]
        self.assertEqual(parts["inputs"], ["id", "separator"])
        self.assertEqual(set(parts["paths"]), {"id"})

    def test_database_projections_retain_their_array_dimensions(self):
        self.controller("""
          def index
            rows = Sample.where(group: params[:group])
            render json: { keys: rows.ids, values: rows.pluck(:value).sort,
                           pairs: rows.pluck(:id, :value) }
          end
        """)
        report = trace_rails(self.root, "GET /samples")
        self.assertEqual(report["gaps"], [])
        fields = outputs(report)
        self.assertEqual(set(fields), {"/keys/*", "/values/*", "/pairs/*/*"})
        for row in fields.values():
            self.assertEqual(set(row["paths"]), {"group"})

    def test_memoized_readers_cannot_assume_the_latest_write(self):
        self.add(
            "app/models/sample.rb",
            """
          class Sample < ApplicationRecord
            def caption
              @caption ||= value
            end
          end
        """,
        )
        self.controller("""
          def update
            row = Sample.find(params[:id])
            row.update!(value: params[:initial])
            row.caption
            row.update!(value: params[:replacement])
            render json: { caption: row.caption }
          end
        """)
        report = trace_rails(self.root, "PATCH /samples/1")
        self.assertEqual(report["result"], "unknown")
        self.assertTrue(any("instance state" in g["reason"] for g in report["gaps"]))

    def test_array_concatenation_keeps_each_response_field_separate(self):
        self.controller("""
          def show
            rows = [{ amount: Sample.find(params[:id]).value }]
            render json: rows + [{ echo: params[:label] }]
          end
        """)
        report = trace_rails(self.root, "GET /samples/1")
        self.assertEqual(report["gaps"], [])
        fields = outputs(report)
        self.assertEqual(fields["/*/echo"]["inputs"], ["label"])
        self.assertEqual(fields["/*/echo"]["queries"], [])
        self.assertEqual(set(fields["/*/amount"]["paths"]), {"id"})

    def test_array_access_selects_values_without_sibling_dependencies(self):
        self.controller("""
          def show
            values = [Sample.find(params[:id]).value, params[:label]]
            render json: { echo: values[1], again: values[-1], amount: values.first }
          end
        """)
        report = trace_rails(self.root, "GET /samples/1")
        self.assertEqual(report["gaps"], [])
        fields = outputs(report)
        for key in ("/echo", "/again"):
            self.assertEqual(fields[key]["inputs"], ["label"])
            self.assertEqual(fields[key]["queries"], [])
        self.assertEqual(set(fields["/amount"]["paths"]), {"id"})

    def test_implicit_record_serialization_is_not_a_scalar_attribute(self):
        for method in ("attributes", "as_json", "serializable_hash", "to_json"):
            with self.subTest(method=method):
                self.controller(f"""
                  def update
                    row = Sample.find(params[:id])
                    row.update!(value: params[:value])
                    render json: row.{method}
                  end
                """)
                report = trace_rails(self.root, "PATCH /samples/1")
                self.assertEqual(report["result"], "unknown")
                self.assertIn("value", report["outputs"][0]["paths"])

    def test_removed_predicates_do_not_select_rendered_records(self):
        for removal in ("unscope(:where)", "unscoped"):
            with self.subTest(removal=removal):
                self.controller(f"""
                  def index
                    base = Sample.where(group: params[:removed])
                    rows = base.{removal}.where(kind: params[:kept])
                    render json: rows.map {{ |row| {{ amount: row.value }} }}
                  end
                """)
                report = trace_rails(self.root, "GET /samples")
                amount = outputs(report)["/*/amount"]
                self.assertEqual(amount["inputs"], ["kept"])
                self.assertNotIn("removed", amount["guard_inputs"])
                self.assertNotIn(report["queries"][0]["node"], amount["queries"])
                self.assertEqual(set(amount["paths"]), {"kept"})

    def test_selective_unscope_leaves_a_gap(self):
        self.controller("""
          def index
            rows = Sample.where(kind: params[:kind], group: params[:group])
            render json: rows.unscope(where: :group).map { |r| { amount: r.value } }
          end
        """)
        self.assertEqual(trace_rails(self.root, "GET /samples")["result"], "unknown")

    def test_inferred_predicates_follow_the_written_column(self):
        self.add(
            "app/models/sample.rb",
            """
          class Sample < ApplicationRecord
            enum :mode, %i[fixed mobile]
          end
        """,
        )
        self.controller("""
          def update
            row = Sample.find(params[:id])
            row.update!(enabled: params[:flag], mode: params[:mode])
            render json: { enabled: row.enabled?, mobile: row.mobile? }
          end
        """)
        report = trace_rails(self.root, "PATCH /samples/1")
        self.assertEqual(report["result"], "unknown")
        fields = outputs(report)
        self.assertEqual(set(fields["/enabled"]["paths"]), {"id", "flag"})
        self.assertEqual(set(fields["/mobile"]["paths"]), {"id", "mode"})

    def test_hash_block_parameters_do_not_inherit_the_entire_hash(self):
        self.controller("""
          def show
            attrs = { amount: Sample.find(params[:id]).value }
            render json: attrs.map { |key, _value| { key: key } }
          end
        """)
        report = trace_rails(self.root, "GET /samples/1")
        self.assertEqual(report["result"], "unknown")
        self.assertNotIn("/*/key/amount", outputs(report))

    def test_safe_navigation_guards_a_constant_getter(self):
        self.add(
            "app/models/sample.rb",
            """
          class Sample < ApplicationRecord
            def caption
              "fixed"
            end
          end
        """,
        )
        self.controller("""
          def show
            label = Sample.find_by(id: params[:id])&.caption
            render json: { label: label, echo: params[:echo] }
          end
        """)
        report = trace_rails(self.root, "GET /samples/1")
        self.assertEqual(report["result"], "unknown")
        self.assertEqual(len(report["queries"]), 1)
        fields = outputs(report)
        self.assertEqual(fields["/label"]["guard_inputs"], ["id"])
        self.assertEqual(fields["/label"]["inputs"], [])
        self.assertEqual(fields["/echo"]["guard_inputs"], [])

    def test_match_selects_only_its_own_verbs(self):
        self.controller(
            "def show; render json: { value: Sample.find(params[:id]).value }; end"
        )
        self.add(
            "config/routes.rb",
            """
            Rails.application.routes.draw do
              match "report/:id", to: "samples#show", via: [:get, :post]
              match "report/:id", to: "other#edit", via: :patch
            end
            """,
        )
        for method in ("GET", "POST"):
            report = trace_rails(self.root, method + " /report/1")
            self.assertEqual(report["result"], "traced", report)
            self.assertEqual(report["route"]["controller"], "samples")
            self.assertEqual(report["route"]["action"], "show")
        self.assertEqual(trace_rails(self.root, "PUT /report/1")["result"], "unknown")

    def test_unsupported_routes_can_shadow_a_later_controller(self):
        self.controller(
            "def show; render json: { value: Sample.find(params[:id]).value }; end"
        )
        for declaration, status in (
            (
                'match "/samples/:id", to: "special#show", via: :get if enabled',
                "unknown",
            ),
            (
                'match "/samples/:id", to: "special#show", via: [:post, :put] if enabled',
                "traced",
            ),
            ('match "/other/:id", to: "special#show", via: :get', "traced"),
            ('get computed_path, to: "special#show"', "unknown"),
        ):
            with self.subTest(declaration=declaration):
                self.add(
                    "config/routes.rb",
                    f"""
                    Rails.application.routes.draw do
                      {declaration}
                      resources :samples
                    end
                """,
                )
                report = trace_rails(self.root, "GET /samples/1")
                self.assertEqual(report["result"], status)
                self.assertEqual(
                    "possible_shadow_line" in report["route"], status == "unknown"
                )

    def test_clearing_a_hash_through_an_alias_removes_its_fields(self):
        self.controller("""
          def show
            payload = { amount: Sample.find(params[:id]).value }
            copy = payload
            copy.clear
            render json: { payload: payload, echo: params[:label] }
          end
        """)
        report = trace_rails(self.root, "GET /samples/1")
        self.assertEqual(report["result"], "unknown")
        self.assertEqual(list(outputs(report)), ["/echo"])
        self.assertEqual(outputs(report)["/echo"]["inputs"], ["label"])
