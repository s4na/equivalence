"""Follow candidate Active Record fields without resolving serialization."""

import tempfile
import unittest
from pathlib import Path

from equivalence import trace_rails
from equivalence.model import Unsupported
from equivalence.rails_graph import Evidence

SCHEMA = """
ActiveRecord::Schema[8.1].define(version: 2025_01_01) do
  create_table "probes", force: :cascade do |t|
    t.string "unit", null: false
    t.integer "scale"
    t.index ["unit"]
  end
end
"""
MODEL = "class Probe < ActiveRecord::Base; end"


class ImplicitFields(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.put(
            "config/routes.rb", "Rails.application.routes.draw { resources :probes }"
        )
        self.model = self.put("app/models/probe.rb", MODEL)
        self.schema = self.put("db/schema.rb", SCHEMA)

    def put(self, relative, content):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        return path

    def trace(self, code, endpoint="GET /probes"):
        self.put(
            "app/controllers/probes_controller.rb",
            f"class ProbesController < ActionController::API\n{code}\nend",
        )
        trace = trace_rails(self.root, endpoint)
        self.assertEqual(trace["result"], "unknown")
        self.assertIn(
            "implicit serialization fields", [g["reason"] for g in trace["gaps"]]
        )
        self.nodes = trace["nodes"]
        self.queries = trace["queries"]
        return {o["field"]: o for o in trace["outputs"]}

    def test_list_points_to_the_schema_and_keeps_the_unresolved_root(self):
        self.schema.write_text(SCHEMA.replace("t.index", "t.timestamps\n    t.index"))
        rows = self.trace(
            "def index; render json: Probe.where(unit: params[:key]); end"
        )
        self.assertEqual(
            set(rows),
            {"", "/*/id", "/*/unit", "/*/scale", "/*/created_at", "/*/updated_at"},
        )
        self.assertEqual(rows["/*/unit"]["inputs"], ["key"])
        (prop,) = self.nodes[rows["/*/unit"]["node"]]["parents"]
        self.assertEqual(self.nodes[prop]["file"], "db/schema.rb")
        self.assertEqual(self.nodes[prop]["line"], 4)

    def test_create_keeps_each_submitted_field_separate(self):
        fields = self.trace(
            """
        def create
          row = Probe.create!(unit: params[:code], scale: params[:gain])
          render json: row, status: :created
        end
        """,
            "POST /probes",
        )
        self.assertEqual(fields["/unit"]["inputs"], ["code"])
        self.assertEqual(fields["/scale"]["inputs"], ["gain"])
        self.assertEqual(fields["/id"]["inputs"], [])
        self.assertEqual(fields["/unit"]["queries"], [self.queries[0]["node"]])

    def test_update_inherits_the_lookup_and_only_the_last_write(self):
        fields = self.trace(
            """
        before_action :load_probe
        def load_probe
          @row = Probe.find_by(id: params[:id])
          render json: { error: "absent" }, status: :not_found unless @row
        end
        def update
          @row.update!(unit: params[:old], scale: params[:gain])
          @row.update!(unit: params[:code])
          render json: @row
        end
        """,
            "PATCH /probes/3",
        )
        self.assertEqual(fields["/error"]["guard_inputs"], ["id"])
        self.assertEqual(fields["/unit"]["guard_inputs"], ["id"])
        self.assertEqual(fields["/unit"]["inputs"], ["code", "id"])
        self.assertEqual(fields["/scale"]["inputs"], ["gain", "id"])
        find, first, last = [q["node"] for q in self.queries]
        self.assertEqual(fields["/unit"]["queries"], [find, last])
        self.assertEqual(fields["/scale"]["queries"], [find, first])

    def test_dynamic_or_partial_schemas_do_not_suggest_outputs(self):
        for schema in (
            SCHEMA.replace("force: :cascade", "id: false"),
            SCHEMA.replace('"unit"', "name()"),
            SCHEMA.replace('"scale"', '"unit"'),
            SCHEMA.replace('"scale"', '"type"'),
            SCHEMA.replace("t.integer", "t.references"),
            SCHEMA.replace("t.integer", "other.integer"),
            SCHEMA.replace('t.index ["unit"]', 't.string "extra" if enabled?'),
            SCHEMA.replace(
                "create_table", 'create_table "probes" do |t|; end\n  create_table'
            ),
            SCHEMA.replace(
                "create_table", 'rename_column "probes", :code, :unit\n  create_table'
            ),
            SCHEMA.replace('"probes"', '"elsewhere"'),
            SCHEMA.replace("ActiveRecord::Schema", "Other::Schema"),
        ):
            with self.subTest(schema=schema):
                self.schema.write_text(schema)
                self.assertEqual(
                    set(self.trace("def index; render json: Probe.all; end")), {""}
                )

    def test_a_missing_lookup_argument_cannot_produce_record_fields(self):
        for method in ("find", "find_by", "find_by!", "where", "order"):
            with self.subTest(method=method):
                rows = self.trace(f"def index; render json: Probe.{method}; end")
                self.assertEqual(set(rows), {""})

    def test_filter_literals_select_record_and_list_fields(self):
        for option, keys in (
            ("only: :unit", ["unit"]),
            ('only: ["id", "scale"]', ["id", "scale"]),
            ("except: :scale", ["id", "unit"]),
            ("except: %w[unit]", ["id", "scale"]),
            ("only: %i[unit], except: :unit", ["unit"]),
            ("only: []", []),
            ("only: [:absent]", []),
        ):
            for expr, prefix in (
                ("Probe.all", "/*/"),
                ("Probe.find(params[:id])", "/"),
            ):
                with self.subTest(expr=expr, option=option):
                    rows = self.trace(f"def index; render json: {expr}, {option}; end")
                    self.assertEqual(set(rows), {""} | {prefix + name for name in keys})

    def test_the_same_filter_applies_to_updates_and_schema_fields(self):
        fields = self.trace(
            """
        def update
          row = Probe.find(params[:id])
          row.update!(unit: params[:code], scale: params[:gain])
          render json: row, only: :unit
        end
        """,
            "PATCH /probes/3",
        )
        self.assertEqual(set(fields), {"", "/unit"})
        for field in fields.values():
            self.assertEqual(field["inputs"], ["code", "id"])

    def test_custom_renderer_does_not_supply_columns_or_writes(self):
        fields = self.trace(
            """
        def render(**opts)
          super(json: {hidden: true})
        end
        def update
          row = Probe.find(params[:id])
          row.update!(unit: params[:code])
          render json: row, only: :unit
        end
        """,
            "PATCH /probes/3",
        )
        self.assertEqual(set(fields), {""})
        self.assertEqual(fields[""]["inputs"], ["id"])

    def test_custom_models_and_render_options_do_not_expand(self):
        for expression in (
            "Probe.select(:unit).first",
            "Probe.all, only: params[:columns]",
            "Probe.all, except: [:unit, selected]",
            "Probe.all, only: :unit, **options",
            "Probe.all, root: true",
            "Probe.all, serializer: Custom",
            "Probe.create!([{unit: 'a'}, {unit: 'b'}])",
        ):
            with self.subTest(expression=expression):
                self.assertEqual(
                    set(self.trace(f"def index; render json: {expression}; end")), {""}
                )
        for model in (
            MODEL.replace("Base;", "Base; def as_json; {}; end;"),
            MODEL.replace("ActiveRecord::Base", "ApplicationRecord"),
        ):
            self.model.write_text(model)
            self.assertEqual(
                set(self.trace("def index; render json: Probe.all; end")), {""}
            )

    def test_the_abstract_parent_cannot_change_serialization(self):
        self.model.write_text("class Probe < ApplicationRecord; end")
        base = (
            "class ApplicationRecord < ActiveRecord::Base; primary_abstract_class; end"
        )
        parent = self.put("app/models/application_record.rb", base)
        action = "def index; render json: Probe.all; end"
        self.assertIn("/*/unit", self.trace(action))
        parent.write_text(base.replace("; end", "; def as_json; {}; end; end"))
        self.assertEqual(set(self.trace(action)), {""})

    def test_schema_is_optional_and_no_other_database_path_is_opened(self):
        self.schema.unlink()
        action = "def index; render json: Probe.order(:id); end"
        self.assertEqual(set(self.trace(action)), {""})
        other = self.put("db/other.rb", SCHEMA)
        self.schema.symlink_to(other)
        self.assertEqual(set(self.trace(action)), {""})
        for path in ("db/other.rb", "db/../db/schema.rb", "db/schema.jbuilder"):
            with self.assertRaises(Unsupported):
                Evidence(self.root).parse(path)
