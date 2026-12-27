"""Rails constant lookup, action filters and association declarations."""

import tempfile
import unittest
from pathlib import Path

from equivalence import trace_rails
from equivalence.discovery import text
from equivalence.rails_graph import Evidence
from equivalence.rails_index import Index


class RailsDeclarations(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ctx = Evidence(self.root)
        self.index = Index(self.ctx)

    def add(self, path, source):
        file = self.root / "app" / (path + ".rb")
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(source)

    def test_inherited_callbacks_and_included_methods_follow_ruby_order(self):
        self.add(
            "controllers/api/base_controller",
            """
            module Api
              class BaseController < ActionController::API
                before_action :load_account
                def index; end
              end
            end
        """,
        )
        self.add(
            "controllers/concerns/batched",
            """
            module Batched
              extend ActiveSupport::Concern
              included { before_action :load_batch, except: %w[new] }
              private
              def load_batch; raise "never run"; end
            end
        """,
        )
        self.add(
            "controllers/api/labels_controller",
            """
            module Api
              class LabelsController < BaseController
                def load_batch; :local; end
                include Batched
                skip_before_action :load_account, only: :new
                prepend_before_action :audit
                with_options only: %i[edit show] do
                  before_action :load_label, :check_access
                end
                private def check_access; end
              end
            end
        """,
        )
        edit = self.index.controller("api/labels", "edit")
        self.assertEqual(
            edit.callbacks,
            ["audit", "load_account", "load_batch", "load_label", "check_access"],
        )
        self.assertIn("index", edit.methods)
        self.assertIn(":local", text(edit.methods["load_batch"]))
        self.assertEqual(edit.private, {"check_access"})
        self.assertEqual(
            self.index.controller("api/labels", "new").callbacks, ["audit"]
        )
        self.assertEqual(self.ctx.gaps, [])

    def test_named_callbacks_resolve_in_registration_order_per_phase(self):
        self.add(
            "controllers/base_controller",
            """
            class BaseController < ActionController::Base
              before_action :active, :superseded, :extra
              prepend_before_action :first, :second
              after_action :active
            end
            """,
        )
        self.add(
            "controllers/concerns/wrapped",
            """
            module Wrapped
              extend ActiveSupport::Concern
              included { around_action :active }
            end
            """,
        )
        self.add(
            "controllers/items_controller",
            """
            class ItemsController < BaseController
              include Wrapped
              self.before_action :late
              self.skip_before_action :active, only: :show
              before_action :superseded, only: :index
              skip_before_action :extra, only: [:show, :index], except: :show
              self.skip_after_action :active
              skip_around_action :active
            end
            """,
        )
        for action, tail in (
            ("show", ["late"]),
            ("index", ["active", "late", "superseded"]),
            ("new", ["active", "late"]),
        ):
            with self.subTest(action=action):
                current = self.index.controller("items", action)
                self.assertEqual(current.callbacks, ["second", "first", *tail])
                self.assertEqual(self.ctx.gaps, [])

    def test_prepended_action_cannot_be_reported_as_fully_traced(self):
        (self.root / "config").mkdir()
        (self.root / "config/routes.rb").write_text(
            "Rails.application.routes.draw { resources :racks }"
        )
        self.add("models/rack", "class Rack < ApplicationRecord; end")
        self.add(
            "controllers/concerns/alternate",
            """
            module Alternate
              def show
                render json: { override: params[:source] }
              end
            end
        """,
        )
        self.add(
            "controllers/racks_controller",
            """
            class RacksController
              prepend Alternate
              def show
                render json: { size: Rack.find(params[:id]).size }
              end
            end
        """,
        )
        trace = trace_rails(self.root, "/racks/1")
        self.assertEqual(trace["result"], "unknown")
        self.assertTrue(any("prepend" in gap["reason"] for gap in trace["gaps"]))

    def test_unsupported_model_mixins_include_singleton_and_conditional_calls(self):
        self.add(
            "models/shelf",
            """
            class Shelf < ApplicationRecord
              extend ::ActiveSupport::Concern, Extras
              self.prepend Audited if enabled?
              class << self
                include Adjustments
              end
              include Missing
            end
        """,
        )
        self.index.model("Shelf")
        self.assertEqual([gap["line"] for gap in self.ctx.gaps], [3, 4, 6, 8])

    def test_scopes_and_associations_resolve_in_a_model_concern(self):
        self.add(
            "models/shelf",
            """
            class Shelf < ApplicationRecord
              include Classified
              belongs_to :container, class_name: 'Archive::Box'
              has_many :categories
              class << self
                def archived; end
              end
            end
        """,
        )
        self.add(
            "models/shelf/classified",
            """
            module Shelf::Classified
              extend ActiveSupport::Concern
              ATTRS = %i[size colour]
              included do
                has_many :authors, through: :volumes, source: :people
                scope :larger, ->(bound) { where(size: bound..) }
              end
              class_methods do
                def smallest; end
              end
            end
        """,
        )
        shelf = self.index.model("Shelf")
        self.assertEqual(
            shelf.associations,
            {
                "container": "Archive::Box",
                "categories": "Category",
                "authors": "Person",
            },
        )
        self.assertEqual(set(shelf.class_methods), {"archived", "smallest", "larger"})
        self.assertEqual(text(shelf.constants["ATTRS"]), "%i[size colour]")
        self.assertEqual(shelf.class_methods["larger"][1].type, "lambda")
        self.assertEqual(self.ctx.gaps, [])

    def test_associations_follow_the_host_and_honor_absolute_names(self):
        self.add(
            "models/zone/rack",
            """class Zone::Rack < ApplicationRecord
              include Parts
              belongs_to :enclosure, class_name: 'Box'
              belongs_to :outer, class_name: '::Box'
              has_many :labels
            end""",
        )
        self.add(
            "models/concerns/parts",
            """module Parts
              extend ActiveSupport::Concern
              included do
                has_many :sensors
              end
            end""",
        )
        for name in (
            "Box",
            "Zone::Box",
            "Sensor",
            "Zone::Sensor",
            "Zone::Rack::Sensor",
        ):
            self.add(
                "models/" + name.lower().replace("::", "/"),
                f"class {name} < ApplicationRecord; end",
            )
        self.assertEqual(
            self.index.model("Zone::Rack").associations,
            {
                "enclosure": "Zone::Box",
                "outer": "Box",
                "sensors": "Zone::Rack::Sensor",
                "labels": "Label",
            },
        )

    def test_scoped_create_preserves_field_paths_on_nested_models(self):
        self.add(
            "models/rack", "class Rack < ApplicationRecord; has_many :sensors; end"
        )
        self.add(
            "models/rack/sensor",
            """class Rack::Sensor < ApplicationRecord
              scope :online, -> { where(online: true) }
            end""",
        )
        self.add(
            "controllers/sensors_controller",
            """class SensorsController < ApplicationController
              def create
                rack = Rack.find(params[:rack_id])
                item = rack.sensors.online.create!(params.expect(sensor: [:name, :unit]))
                render json: { label: item.name, units: item.unit }
              end
            end""",
        )
        (self.root / "config").mkdir()
        (self.root / "config/routes.rb").write_text(
            "Rails.application.routes.draw { resources :sensors, only: :create }"
        )
        report = trace_rails(self.root, "POST /sensors")
        self.assertIn(
            ("Rack::Sensor", "create!"),
            [(q["model"], q["operation"]) for q in report["queries"]],
        )
        paths = {out["field"]: out["paths"] for out in report["outputs"]}
        self.assertIn("sensor.name", paths["/label"])
        self.assertNotIn("sensor.unit", paths["/label"])
        self.assertIn("sensor.unit", paths["/units"])
        self.assertNotIn("sensor.name", paths["/units"])

    def test_model_callbacks_keep_their_source_and_lifecycle_event(self):
        self.add(
            "models/base_item",
            """
            class BaseItem < ApplicationRecord
              after_find :read_label
            end
        """,
        )
        self.add(
            "models/concerns/audited",
            """
            module Audited
              extend ActiveSupport::Concern
              included do
                after_update_commit :log_change
                after_commit :index_new, on: :create
                before_validation { normalize }
              end
            end
        """,
        )
        self.add(
            "models/shelf",
            """
            class Shelf < BaseItem
              include Audited
              around_save :lock
              after_touch :notify if enabled?
              self.set_callback :destroy, :before, :check
              set_callback event, :after, :report
              def helper
                before_create :not_a_declaration
              end
            end
        """,
        )
        shelf = self.index.model("Shelf")
        self.assertEqual(shelf.callbacks, [])
        self.assertEqual(
            [event for event, _ in shelf.model_callbacks],
            [
                "find",
                "update",
                "create",
                "validation",
                "save",
                "touch",
                "destroy",
                "*",
            ],
        )
        _, callback = shelf.model_callbacks[1]
        self.assertEqual(
            self.ctx.location(callback)["file"], "app/models/concerns/audited.rb"
        )
        self.assertEqual(self.ctx.gaps, [])

    def test_unfollowed_action_callbacks_leave_a_gap_only_where_applicable(self):
        for phase in ("around", "after"):
            for prefix in ("", "append_", "prepend_", "skip_"):
                name = f"{prefix}{phase}_action"
                with self.subTest(callback=name):
                    self.add(
                        "controllers/racks_controller",
                        f"""
                        class RacksController
                          before_action :load
                          {name} :wrap, except: :new
                        end
                    """,
                    )
                    ctx = Evidence(self.root)
                    index = Index(ctx)
                    self.assertEqual(
                        index.controller("racks", "new").callbacks, ["load"]
                    )
                    self.assertEqual(ctx.gaps, [])
                    self.assertEqual(
                        index.controller("racks", "show").callbacks, ["load"]
                    )
                    self.assertEqual(len(ctx.gaps), 1)
                    self.assertIn(name, ctx.gaps[0]["reason"])

    def test_around_block_prevents_a_complete_trace(self):
        (self.root / "config").mkdir()
        (self.root / "config/routes.rb").write_text(
            "Rails.application.routes.draw { resources :racks }"
        )
        self.add("models/rack", "class Rack < ApplicationRecord; end")
        self.add(
            "controllers/racks_controller",
            """
            class RacksController
              around_action only: :show do |controller, action|
                action.call if controller.params[:allow]
              end
              def show
                render json: { size: Rack.find(params[:id]).size }
              end
            end
        """,
        )
        trace = trace_rails(self.root, "/racks/1")
        self.assertEqual(trace["result"], "unknown")
        self.assertTrue(any("around_action" in g["reason"] for g in trace["gaps"]))
        self.assertEqual(trace["outputs"][0]["inputs"], ["id"])

    def test_dynamic_callback_and_invalid_references_are_not_assumed(self):
        self.add(
            "controllers/racks_controller",
            """
            class RacksController
              before_action :secure, if: :required?
              before_action :populate, only: actions
              before_action :scan, only: :edit, if: :active?
              before_action :publish, only: %I[#{key}]
              before_action :bound
              skip_before_action :bound, if: :configured?
            end
        """,
        )
        self.assertEqual(self.index.controller("racks", "show").callbacks, [])
        self.assertEqual([g["line"] for g in self.ctx.gaps], [3, 4, 6, 8])
        self.assertFalse(self.index.controller("../other", "show").methods)
        self.assertIsNone(self.index.model("X::../Other"))
