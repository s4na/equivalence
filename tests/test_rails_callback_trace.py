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

    def test_a_response_does_not_replace_a_return_in_a_before_callback(self):
        for finish in ("", "return"):
            with self.subTest(finish=finish):
                report = self.trace(f"""
                    before_action :gate
                    after_action :success
                    def gate
                      @key = params[:good]
                      if params[:deny]
                        @key = params[:blocked]
                        head :forbidden
                        {finish}
                      end
                      Sample.create!(name: @key)
                    end
                    def show; render json: {{key: @key}}; end
                    def success; Sample.create!(name: @key); end
                """)
                *inside, after = report["queries"]
                expected = [["good"]] if finish else [["blocked"], ["good"]]
                self.assertCountEqual([q["inputs"] for q in inside], expected)
                self.assertEqual(after["inputs"], ["good"])
                (out,) = report["outputs"]
                self.assertEqual(out["inputs"], ["good"])
                self.assertEqual(out["guard_inputs"], ["deny"])

    def test_a_denial_runs_the_rest_of_each_enclosing_statement_list(self):
        report = self.trace("""
            before_action :gate
            after_action :success
            def gate
              @row = Sample.find(params[:id])
              if params[:enabled]
                if params[:deny]
                  @row.update!(name: params[:blocked])
                  render json: { error: params[:message] }, status: :forbidden
                end
                Sample.create!(inner: @row.name)
              end
              Sample.create!(outer: @row.name)
            end
            def show; render json: {name: @row.name}; end
            def success; Sample.create!(success: @row.name); end
        """)
        for key in ("inner", "outer"):
            calls = [q for q in report["queries"] if key in q["arguments"]]
            self.assertCountEqual(
                [q["inputs"] for q in calls], [["blocked", "id"], ["id"]]
            )
        self.assertEqual(report["queries"][-1]["inputs"], ["id"])
        error, value = report["outputs"]
        self.assertEqual(error["inputs"], ["message"])
        self.assertEqual(value["inputs"], ["id"])
        self.assertEqual(value["guard_inputs"], ["deny", "enabled"])

    def test_returns_after_an_existing_response_do_not_decide_action_entry(self):
        report = self.trace("""
            before_action :gate
            after_action :success
            def gate
              @key = params[:good]
              if params[:deny]
                @key = params[:blocked]
                head :forbidden
              end
              return if params[:skip]
              Sample.create!(name: @key)
            end
            def show; render json: {key: @key}; end
            def success; Sample.create!(name: @key); end
        """)
        *inside, after = report["queries"]
        self.assertCountEqual([q["inputs"] for q in inside], [["blocked"], ["good"]])
        self.assertEqual(after["inputs"], ["good"])
        (out,) = report["outputs"]
        self.assertEqual(out["guard_inputs"], ["deny"])
        self.assertEqual(out["inputs"], ["good"])

    def test_response_in_an_expression_or_helper_keeps_a_gap(self):
        for body in (
            "@key = if params[:deny]; head :forbidden; params[:halt]; else; params[:good]; end",
            "@key = params[:good]; check",
        ):
            with self.subTest(body=body):
                report = self.trace(f"""
                    before_action :gate
                    def gate; {body}; end
                    def check; head :forbidden if params[:deny]; end
                    def show; render json: {{ key: @key }}; end
                """)
                self.assertTrue(
                    any("conditional response" in g["reason"] for g in report["gaps"])
                )
                self.assertEqual(report["outputs"][0]["inputs"], ["good"])

    def test_multiple_responses_leave_separate_candidates_at_the_same_site(self):
        report = self.trace("""
            before_action :gate
            def gate
              case params[:status]
              when "blocked"
                @key = params[:blocked]
                head :forbidden
              when "missing"
                @key = params[:missing]
                head :not_found
              else
                @key = params[:good]
              end
              Sample.create!(name: @key)
            end
            def show; render json: {key: @key}; end
        """)
        self.assertCountEqual(
            [q["inputs"] for q in report["queries"]],
            [["blocked"], ["missing"], ["good"]],
        )
        sites = {report["nodes"][q["node"]]["line"] for q in report["queries"]}
        self.assertEqual(len(sites), 1)
        (out,) = report["outputs"]
        self.assertEqual(out["inputs"], ["good"])
        self.assertEqual(out["guard_inputs"], ["status"])
        self.assertIn(
            "statements after a conditional callback response",
            [g["reason"] for g in report["gaps"]],
        )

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
