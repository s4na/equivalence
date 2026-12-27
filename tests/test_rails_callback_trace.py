"""Possible request paths through named before and after actions."""

import tempfile
import unittest
from pathlib import Path

from equivalence.rails_trace import trace_rails


class CallbackTrace(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.add(
            "config/routes.rb", "Rails.application.routes.draw { resources :samples }"
        )
        self.add("app/models/sample.rb", "class Sample < ApplicationRecord; end")

    def add(self, name, code):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(code)

    def trace(self, code):
        self.add(
            "app/controllers/samples_controller.rb",
            "raise 'do not load'\nclass SamplesController < ApplicationController\n"
            + code
            + "\nend",
        )
        report = trace_rails(self.root, "GET /samples/1")
        self.assertEqual(report["result"], "unknown")
        return report

    def test_guarded_denial_keeps_action_and_after_paths_as_candidates(self):
        for declarations in (
            "before_action :deny, if: :blocked?",
            "before_action :deny; skip_before_action :deny, unless: :blocked?",
        ):
            with self.subTest(declarations=declarations):
                report = self.trace(
                    declarations
                    + """
                    after_action :audit, if: :record?
                    after_action :finish
                    def show
                      render json: { label: Sample.find(params[:id]).label }
                    end
                    private
                    def blocked?; params[:lock]; end
                    def deny; head :forbidden; end
                    def record?; params[:save]; end
                    def audit; Sample.create!(tag: params[:tag]); end
                    def finish; Sample.create!(tag: params[:finish]); end
                """
                )
                (row,) = report["outputs"]
                self.assertEqual(row["inputs"], ["id"])
                self.assertEqual(row["guard_inputs"], ["lock"])
                lookup, finish, audit = report["queries"]
                self.assertEqual(row["queries"], [lookup["node"]])
                self.assertEqual(finish["inputs"], ["finish"])
                self.assertEqual(audit["inputs"], ["tag"])
                nodes = report["nodes"]
                guards = nodes[lookup["node"]]["guards"]
                self.assertEqual(nodes[finish["node"]]["guards"], guards)
                self.assertEqual(len(guards), 1)
                self.assertEqual(len(nodes[audit["node"]]["guards"]), 2)

    def test_conditional_write_is_merged_without_changing_other_fields(self):
        report = self.trace("""
            before_action :load
            before_action :edit, unless: :locked?
            def show
              render json: { label: @row.label, code: @row.code }
            end
            def load; @row = Sample.find(params[:id]); end
            def locked?; params[:lock]; end
            def edit; @row.update!(label: params[:label]); end
        """)
        label, code = report["outputs"]
        self.assertEqual(label["inputs"], ["id", "label"])
        self.assertEqual(label["guard_inputs"], ["lock"])
        self.assertEqual(code["inputs"], ["id"])
        self.assertEqual(code["guard_inputs"], [])
        self.assertEqual(
            [q["operation"] for q in report["queries"]], ["find", "update!"]
        )

    def test_conditional_assignment_joins_values_in_declaration_order(self):
        report = self.trace("""
            before_action :load
            before_action :override, if: :alternate?
            def show
              render json: { label: @label, echo: params[:echo] }
            end
            def load; @label = Sample.find(params[:id]).label; end
            def alternate?; params[:alternate]; end
            def override; @label = params[:title]; end
        """)
        label, echo = report["outputs"]
        self.assertEqual(label["inputs"], ["id", "title"])
        self.assertEqual(label["guard_inputs"], ["alternate"])
        self.assertEqual(echo["guard_inputs"], [])

    def test_a_denial_discards_state_and_writes_on_the_stopped_path(self):
        report = self.trace("""
            before_action :load
            before_action :deny, if: :blocked?
            def show; render json: { label: @row.label, code: @code }; end
            def load
              @row = Sample.find(params[:id])
              @row.update!(label: params[:saved])
              @code = params[:code]
            end
            def blocked?; params[:lock]; end
            def deny
              @row.update!(label: params[:detail])
              @code = params[:other]
              head :forbidden
            end
        """)
        label, code = report["outputs"]
        self.assertEqual(label["inputs"], ["id", "saved"])
        self.assertEqual(code["inputs"], ["code"])
        self.assertEqual(report["queries"][-1]["inputs"], ["detail"])

    def test_nested_stop_keeps_early_and_implicit_return_states_separate(self):
        changes = """
            @row.update!(label: params[:detail])
            @code = params[:halt]
            head :forbidden
        """
        for body in (
            f"if params[:inner]; {changes}; return; end",
            f"return unless params[:inner]; {changes}",
            f"if params[:inner]; {changes}; end",
        ):
            with self.subTest(body=body):
                report = self.trace(f"""
                    before_action :load
                    before_action :maybe, if: :enabled?
                    after_action :audit
                    def load; @row = Sample.find(params[:id]); @code = params[:normal]; end
                    def enabled?; params[:flag]; end
                    def maybe; {body}; end
                    def show; render json: {{ value: @code, label: @row.label }}; end
                    def audit; Sample.create!(name: @code); end
                """)
                value, label = report["outputs"]
                self.assertEqual(value["inputs"], ["normal"])
                self.assertEqual(label["inputs"], ["id"])
                self.assertEqual(value["guard_inputs"], ["flag", "inner"])
                self.assertEqual(report["queries"][-1]["inputs"], ["normal"])
                self.assertEqual(report["queries"][1]["inputs"], ["detail"])

    def test_definite_denial_stops_action_and_after_callbacks(self):
        report = self.trace("""
            before_action :deny
            after_action :audit
            def deny; head :forbidden; end
            def show; render json: { label: Sample.find(params[:id]).label }; end
            def audit; Sample.create!(tag: params[:tag]); end
        """)
        self.assertEqual(report["queries"], [])
        self.assertEqual(report["outputs"], [])

    def test_implicit_render_precedes_after_effects_and_rejects_another_response(self):
        self.add("app/views/samples/show.json.jbuilder", "json.label @row.label")
        report = self.trace("""
            after_action :invalid
            after_action :change
            def show; @row = Sample.find(params[:id]); end
            def change; @row.update!(label: params[:detail]); end
            def invalid; respond; end
            def respond; render json: { other: params[:other] }; end
        """)
        (row,) = report["outputs"]
        self.assertEqual(row["inputs"], ["id"])
        self.assertEqual(report["queries"][-1]["inputs"], ["detail"])
        self.assertTrue(
            any("response inside" in gap["reason"] for gap in report["gaps"])
        )

    def test_unknown_options_cannot_stop_the_action(self):
        for options in ("with_options filters do", "with_options only: :show do |opt|"):
            with self.subTest(options=options):
                report = self.trace(
                    options
                    + """
                    before_action :deny
                  end
                  def deny; head :forbidden; end
                  def show; render json: { label: Sample.find(params[:id]).label }; end
                """
                )
                self.assertEqual(report["outputs"][0]["inputs"], ["id"])
                self.assertTrue(
                    any("with_options" in g["reason"] for g in report["gaps"])
                )
