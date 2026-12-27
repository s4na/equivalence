"""Check HTTP boundaries and projected JSON with independent Rails snippets."""

import tempfile
import unittest
from pathlib import Path

from equivalence import trace_rails


def outputs(report):
    return {row["field"]: row for row in report["outputs"]}


class RequestBoundaries(unittest.TestCase):
    def trace(self, controller, parent="", model="", extra=None):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        files = {
            "config/routes.rb": "Rails.application.routes.draw { resources :probes }",
            "app/controllers/application_controller.rb": f"""
                class ApplicationController < ActionController::Base
                  {parent}
                end
            """,
            "app/controllers/probes_controller.rb": f"""
                class ProbesController < ApplicationController
                  {controller}
                end
            """,
            "app/models/probe.rb": f"class Probe < ApplicationRecord\n{model}\nend",
            **(extra or {}),
        }
        for name, data in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(data)
        return trace_rails(root, "GET /probes")

    def test_explicit_json_keys_follow_only_their_own_columns(self):
        report = self.trace(
            """
          def index
            row = Probe.create!(params.require(:packet).permit(:gain, :mode))
            render json: { level: row.gain, flag: row.mode }
          end
        """,
            parent="wrap_parameters :packet, include: %i[gain unused], format: [:json]",
        )
        fields = outputs(report)
        self.assertEqual(set(fields["/level"]["paths"]), {"gain", "packet.gain"})
        self.assertEqual(set(fields["/flag"]["paths"]), {"packet.mode"})
        self.assertEqual(report["result"], "unknown")

    def test_format_and_child_overrides_control_flat_aliases(self):
        action = "def index; render json: {a: params.dig(:packet, :gain)}; end"
        wrapper = "wrap_parameters :packet, include: %w[gain]"
        for parent, child, flat in [
            (wrapper, "", True),
            (wrapper, "wrap_parameters false", False),
            (wrapper, "wrap_parameters false if disabled?", False),
            (wrapper, wrapper + ", format: [:xml]", False),
            (wrapper, wrapper + ', format: ["json"]', False),
            (wrapper, "wrap_parameters :packet, include: fields", False),
            ("wrap_parameters false", wrapper, False),
            ("wrap_parameters false", wrapper + ", format: :json", True),
        ]:
            with self.subTest(parent=parent, child=child):
                report = self.trace(child + "\n" + action, parent)
                self.assertEqual(
                    outputs(report)["/a"]["inputs"],
                    ["gain", "packet.gain"] if flat else ["packet.gain"],
                )

    def test_conditional_writes_keep_previous_values_without_crossing_columns(self):
        report = self.trace("""
          def index
            row = Probe.find(params[:key])
            row.update!(sample: params[:prior])
            row.update!(attributes)
            render json: { mode: row.mode, sample: row.sample }
          end
          def attributes
            if params[:binary]
              {sample: request.body.read}
            else
              params.permit(:mode)
            end
          end
        """)
        fields = outputs(report)
        self.assertEqual(
            set(fields["/sample"]["paths"]), {"key", "@request.body", "prior"}
        )
        self.assertEqual(set(fields["/mode"]["paths"]), {"key", "mode"})
        values = report["queries"][-1]["arguments"]
        self.assertEqual(values["mode"]["inputs"], ["mode"])
        self.assertIn("binary", values["sample"]["guard_inputs"])
        self.assertEqual(report["result"], "unknown")

    def test_an_optional_first_update_keeps_the_constructor_value(self):
        report = self.trace("""
          def index
            row = Probe.new(sample: params[:initial])
            row.update!(params[:replace] ? {sample: params[:next]} : {gain: params[:gain]})
            render json: {sample: row.sample}
          end
        """)
        self.assertEqual(set(outputs(report)["/sample"]["paths"]), {"initial", "next"})

    def test_raw_body_is_separate_from_named_parameters(self):
        report = self.trace("""
          def index
            render json: { raw: request.raw_post, nested: params.dig(:request, :body),
                           literal: params["@request.body"] }
          end
        """)
        fields = outputs(report)
        self.assertEqual(fields["/raw"]["inputs"], ["@request.body"])
        self.assertEqual(fields["/nested"]["inputs"], ["request.body"])
        self.assertEqual(fields["/literal"]["inputs"], ["@@request.body"])

    def test_raw_post_and_shadowed_receivers(self):
        for body, raw in [
            ("request.raw_post", True),
            ("self.request.body.read", True),
            ("request.body.read(4)", False),
            ("feed.body.read", False),
            ("begin; request = feed; request.raw_post; end", False),
        ]:
            with self.subTest(body=body):
                report = self.trace(f"def index; render json: {{raw: {body}}}; end")
                self.assertEqual(
                    "@request.body" in outputs(report)["/raw"]["inputs"], raw
                )
        shadowed = self.trace(
            "def request; feed; end\ndef index; render json: {raw: request.raw_post}; end"
        )
        self.assertNotIn("@request.body", outputs(shadowed)["/raw"]["inputs"])

    def test_super_forwards_the_current_local_or_explicit_argument(self):
        parent = "def lookup(code); Probe.find_by(code: code); end"
        for call, expected in [
            ("super", "second"),
            ("super(params[:third])", "third"),
        ]:
            with self.subTest(call=call):
                report = self.trace(
                    f"""
                  def index
                    render json: {{label: lookup(params[:first]).name}}
                  end
                  def lookup(code)
                    code = params[:second]
                    {call}
                  end
                """,
                    parent,
                )
                self.assertEqual(set(outputs(report)["/label"]["paths"]), {expected})
        missing = self.trace("def index; super(); end")
        self.assertEqual(missing["result"], "unknown")
        self.assertFalse(missing["queries"])

    def test_paging_keyword_preserves_the_relation_and_enum(self):
        helper = "set_page_and_extract_portion_from"
        for keyword, known in [
            ("per_page", True),
            ("ordered_by", True),
            ("other", False),
        ]:
            report = self.trace(
                f"def index; {helper} Probe.online.where(code: params[:sensor]), {keyword}: params[:setting]; end",
                model="enum :state, { offline: 0, online: 1 }, default: :offline",
                extra={
                    "Gemfile.lock": "GEM\n  specs:\n    geared_pagination (1.0.0)\n",
                    "app/views/probes/index.json.jbuilder": "json.array! @page.records, :code",
                },
            )
            self.assertEqual("sensor" in outputs(report)["/*/code"]["paths"], known)
            self.assertEqual(helper in report["assumed_assignments"], known)
            self.assertEqual(report["queries"][0].get("enum"), {"state": "online"})
            if known:
                row = outputs(report)["/*/code"]
                self.assertNotIn("setting", row["inputs"])
                self.assertTrue({"page", "setting"} <= set(row["guard_inputs"]))
            self.assertEqual(report["result"], "unknown")

    def trace_action(self, render, view, *, extra=""):
        return self.trace(
            f"""
              def index
                @rows = Probe.where(group: params[:code]).order(:id)
                deliver
              end
              private
              def deliver
                local = params[:other]
                {render}
              end
              {extra}
            """,
            extra={
                "app/views/probes/index.json.jbuilder": view,
                "app/views/probes/_chip.json.jbuilder": """
                    json.extract! chip, :id
                    json.size chip.width
                """,
            },
        )

    def test_explicit_json_format_uses_the_routed_action(self):
        for render, view in (
            (
                "render formats: [:json], layout: false",
                'json.array! @rows, partial: "probes/chip", as: :chip',
            ),
            (
                "render(layout: false, formats: :json)",
                "json.array!(@rows) { |t| json.extract! t, :id; json.size t.width }",
            ),
        ):
            with self.subTest(render=render):
                report = self.trace_action(render, view)
                self.assertEqual(report["result"], "traced", report["gaps"])
                queries = report["queries"]
                self.assertEqual([q["operation"] for q in queries], ["where", "order"])
                fields = outputs(report)
                self.assertEqual(set(fields), {"/*/id", "/*/size"})
                for field, column in (("/*/id", "id"), ("/*/size", "width")):
                    row = fields[field]
                    self.assertEqual(row["queries"], [q["node"] for q in queries])
                    self.assertEqual(row["inputs"], ["code"])
                    path = [report["nodes"][n] for n in row["paths"]["code"]]
                    self.assertIn(
                        column, [n["label"] for n in path if n["kind"] == "attribute"]
                    )

    def test_view_cannot_see_a_controller_local(self):
        report = self.trace_action(
            "render formats: [:json], layout: false", "json.x local"
        )
        self.assertEqual(report["result"], "unknown")
        self.assertEqual(report["outputs"][0]["inputs"], [])

    def test_unsupported_render_does_not_guess_the_action(self):
        literal = "render formats: [:json], layout: false"
        for render, extra in (
            ("render :index, formats: [:html], layout: false", ""),
            ("render formats: [:html], layout: false", ""),
            ("render formats: [:json, :html], layout: false", ""),
            ("render formats: params[:format], layout: false", ""),
            ("render formats: [:json], layout: pick", ""),
            (literal + ", variants: :compact", ""),
            (literal + ", **opts", ""),
            (literal + ", formats: [:json]", ""),
            (literal + " do; end", ""),
            (literal, "def render(**opts); end"),
        ):
            with self.subTest(render=render, extra=extra):
                report = self.trace_action(render, "json.x @rows.count", extra=extra)
                self.assertEqual(report["result"], "unknown")
                self.assertEqual(report["outputs"], [])

    def test_inline_partial_requires_an_alias(self):
        report = self.trace(
            "def index; @rows = Probe.all; end",
            extra={
                "app/views/probes/index.json.jbuilder": 'json.values @rows, partial: "probes/item"',
                "app/views/probes/_item.json.jbuilder": "json.code item.code",
            },
        )
        self.assertEqual(report["outputs"], [])
        self.assertEqual(report["result"], "unknown")

    def test_named_partials_follow_cardinality_through_a_join(self):
        report = self.trace(
            "def index; @probe = Probe.find(params[:key]); end",
            model="has_many :links\nhas_many :readers, through: :links\nscope :visible, -> { where(hidden: false) }",
            extra={
                "app/models/link.rb": 'class Link < ApplicationRecord; belongs_to :reader, class_name: "Meter"; end',
                "app/models/meter.rb": "class Meter < ApplicationRecord; end",
                "app/views/probes/index.json.jbuilder": """
                    json.related @probe.readers.limit(3), partial: "probes/item", as: :item
                    json.single @probe.readers.first, partial: "probes/item", as: :item
                    json.array! @probe.readers, partial: "probes/item", as: :item
                    json.filtered Probe.where(code: params[:code]), partial: "probes/item", as: :item
                    json.scoped Probe.visible, partial: "probes/item", as: :item
                    json.list Probe.find([1, 2]), partial: "probes/item", as: :item
                    json.loaded Probe.all.to_a, partial: "probes/item", as: :item
                    json.one Probe.all.to_a.first, partial: "probes/item", as: :item
                """,
                "app/views/probes/_item.json.jbuilder": "json.code item.code",
            },
        )
        fields = outputs(report)
        self.assertEqual(
            set(fields),
            {
                "/related/*/code",
                "/single/code",
                "/*/code",
                "/filtered/*/code",
                "/scoped/*/code",
                "/loaded/*/code",
                "/one/code",
                "/list/*/code",
            },
        )
        self.assertEqual(set(fields["/related/*/code"]["paths"]), {"key"})
        self.assertEqual(set(fields["/filtered/*/code"]["paths"]), {"code"})
        self.assertIn(
            ("Meter", "limit"),
            {(q["model"], q["operation"]) for q in report["queries"]},
        )
        self.assertEqual(report["result"], "unknown")
