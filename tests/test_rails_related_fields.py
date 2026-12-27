"""Trace selected fields of a conventional collection through its owner."""

import tempfile
import unittest
from pathlib import Path

from equivalence import trace_rails

OWNER = "class Tray < ActiveRecord::Base; has_many :probes; end"
ITEM = "class Probe < ActiveRecord::Base; belongs_to :tray; end"
SCHEMA = """
ActiveRecord::Schema.define do
  create_table :trays do |t|
    t.string :label
  end
  create_table :probes do |t|
    t.bigint :tray_id
    t.string :unit
    t.integer :scale
  end
end
"""


class RelatedFields(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.put(
            "config/routes.rb",
            """
        Rails.application.routes.draw do
          get "/trays/:tray/probes", to: "probes#index"
        end
        """,
        )
        self.put("app/models/tray.rb", OWNER)
        self.put("app/models/probe.rb", ITEM)
        self.put("db/schema.rb", SCHEMA)

    def put(self, name, source):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)

    def fields(self, expression, lookup="Tray.find_by(id: params[:tray])"):
        self.put(
            "app/controllers/probes_controller.rb",
            f"""
        class ProbesController < ActionController::API
          before_action :load_tray
          def index
            rows = @tray.probes
            render json: {expression}
          end
          def load_tray
            @tray = {lookup}
            render json: {{ error: "absent" }}, status: :not_found unless @tray
          end
        end
        """,
        )
        result = trace_rails(self.root, "GET /trays/2/probes")
        self.assertEqual(result["result"], "unknown")
        self.queries = result["queries"]
        return {o["field"]: o for o in result["outputs"]}

    def test_only_listed_fields_follow_the_parent_query(self):
        fields = self.fields("rows.order(:id), only: %i[id unit]")
        self.assertEqual(set(fields), {"", "/*/id", "/*/unit", "/error"})
        self.assertEqual(fields["/*/unit"]["inputs"], ["tray"])
        self.assertEqual(
            fields["/*/unit"]["queries"], [q["node"] for q in self.queries]
        )
        self.assertEqual(fields["/error"]["guard_inputs"], ["tray"])
        self.assertEqual(fields["/error"]["inputs"], [])

    def test_the_owner_guard_is_distinct_from_the_child_filter(self):
        fields = self.fields(
            "rows.where(unit: params[:filter]).order(id: :desc).offset(1).limit(2), except: :tray_id"
        )
        self.assertEqual(set(fields), {"", "/*/id", "/*/unit", "/*/scale", "/error"})
        self.assertEqual(
            [q["operation"] for q in self.queries],
            ["find_by", "where", "order", "offset", "limit"],
        )
        self.assertEqual(fields["/*/scale"]["inputs"], ["filter", "tray"])
        self.assertEqual(fields["/*/scale"]["guard_inputs"], ["tray"])
        self.assertEqual(
            fields["/*/scale"]["queries"], [q["node"] for q in self.queries]
        )

    def test_no_extra_fields_for_opaque_filters_and_projections(self):
        for expression in (
            "rows, except: dynamic",
            "rows.where.order(:id), only: :id",
            "rows.select(:id).order(:id), only: :unit",
            "rows.limit(2).reselect(:id).all",
            "rows, serializer: Custom",
        ):
            with self.subTest(expression=expression):
                self.assertEqual(set(self.fields(expression)), {"", "/error"})
        for lookup in (
            "Tray.select(:label).find(params[:tray])",
            "Tray.find_by",
            "Tray.all",
        ):
            with self.subTest(lookup=lookup):
                fields = self.fields("rows.order(:id)", lookup=lookup)
                self.assertFalse(any(name.startswith("/*/") for name in fields))

    def test_both_models_and_the_foreign_key_must_agree(self):
        for filename, original, replacement in (
            ("tray.rb", OWNER, "has_many :probes, -> { select(:id) }"),
            ("tray.rb", OWNER, "has_many :probes, through: :sensors"),
            ("tray.rb", OWNER, "has_many :probes, foreign_key: :location_id"),
            ("probe.rb", ITEM, "belongs_to :other"),
            ("probe.rb", ITEM, "belongs_to :tray; def as_json; {}; end"),
        ):
            with self.subTest(replacement=replacement):
                changed = original.split(";")[0] + "; " + replacement + "; end"
                self.put("app/models/" + filename, changed)
                fields = self.fields("rows.order(:id), only: :unit")
                self.assertFalse(any(name.startswith("/*/") for name in fields))
                self.put("app/models/" + filename, original)
        for source in (
            SCHEMA.replace("tray_id", "other_id"),
            SCHEMA.replace("bigint", "string"),
            SCHEMA.replace("create_table :trays", "create_table :trays, id: false"),
            SCHEMA.replace("create_table :trays", "create_table :other"),
            SCHEMA.replace(
                "create_table :trays",
                "create_table :trays do |t|; end; create_table :trays",
            ),
        ):
            with self.subTest(source=source):
                self.put("db/schema.rb", source)
                self.assertEqual(set(self.fields("rows.order(:id)")), {"", "/error"})

    def test_parent_nouns_ending_in_lf_require_the_matching_plural(self):
        self.put("app/models/shelf.rb", OWNER.replace("Tray", "Shelf"))
        self.put("app/models/probe.rb", ITEM.replace("tray", "shelf"))
        for table in ("shelves", "shelfs"):
            with self.subTest(table=table):
                schema = SCHEMA.replace("trays", table).replace("tray_id", "shelf_id")
                self.put("db/schema.rb", schema)
                fields = self.fields("rows, only: :unit", "Shelf.find(params[:tray])")
                self.assertEqual("/*/unit" in fields, table == "shelves")
