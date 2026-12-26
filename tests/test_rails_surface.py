"""Identify review work without loading an application or exposing arguments."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from equivalence.model import Unsupported
from equivalence.rails_surface import rails_surface


class RailsSurface(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def write(self, name, source=""):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)
        return path

    def scan(self):
        report = rails_surface(self.root)
        self.assertEqual(report["scope"], "static_candidates")
        self.assertNotIn("hidden_value", json.dumps(report))
        for item in report["surfaces"].values():
            self.assertTrue(item["review"])
            self.assertGreaterEqual(item["hits"], len(item["evidence"]))
            self.assertTrue(item["evidence"])
        return report

    def test_model_defaults_and_indirect_writes(self):
        self.write(
            "app/models/entry.rb",
            """class Entry < ApplicationRecord
          belongs_to :owner
          belongs_to :label, optional: true
          has_many :lines, after_add: :hidden_value, dependent: :destroy
          encrypts :hidden_value
          self.primary_key = [:owner_id, :position]
          after_commit :notify
          def refresh
            connected_to(role: :writing) { transaction { Line.where(owner: self).delete_all } }
          end
        end""",
        )
        report = self.scan()
        groups = report["surfaces"]
        self.assertTrue(
            {
                "models",
                "validations",
                "associations",
                "callbacks",
                "encryption",
                "composite_keys",
                "databases",
                "transactions",
                "queries",
            }
            <= groups.keys()
        )
        self.assertEqual([x["line"] for x in groups["validations"]["evidence"]], [2])
        self.assertEqual(
            {x["signal"] for x in groups["callbacks"]["evidence"]},
            {"after_add", "dependent", "after_commit"},
        )
        self.assertFalse(report["truncated"])
        self.assertFalse(report["gaps"])

    def test_request_and_runtime_hooks(self):
        self.write(
            "config/routes.rb",
            """Rails.application.routes.draw do
          concern :hidden_value do
            resources :items
          end
          mount Library::Engine => "/hidden_value"
        end""",
        )
        self.write(
            "config/application.rb",
            """class Application < Rails::Application
          config.middleware.use Trace
          config.autoload_paths << "hidden_value"
        end""",
        )
        self.write(
            "app/controllers/entries_controller.rb",
            """class EntriesController < ActionController::API
          protect_from_forgery
          before_action :hidden_value
          rescue_from Missing, with: :hidden_value
          def show
            session[:hidden_value] = params.expect(:name)
            ActiveSupport::Notifications.instrument("hidden_value") do
              Rails.cache.fetch("hidden_value") { Time.zone.now }
            end
          end
        end""",
        )
        groups = self.scan()["surfaces"]
        self.assertTrue(
            {
                "routes",
                "engines",
                "middleware",
                "configuration",
                "autoload",
                "controllers",
                "api",
                "security",
                "callbacks",
                "errors",
                "sessions",
                "notifications",
                "cache",
                "i18n",
            }
            <= groups.keys()
        )
        self.assertIn("concern", [x["signal"] for x in groups["routes"]["evidence"]])

    def test_anonymous_block_forwarding_requires_valid_ruby(self):
        self.write(
            "app/helpers/form.rb",
            """def submit(&)
  form_with model: "名, &", &
end
def jump(&)
  link_to "page", &
end""",
        )
        self.write("invalid.rb", "def broken; form_with model: nil, &\nend")
        report = self.scan()
        self.assertEqual([g["file"] for g in report["gaps"]], ["invalid.rb"])
        self.assertEqual(report["surfaces"]["forms"]["evidence"][0]["line"], 2)
        self.assertEqual(report["surfaces"]["helpers"]["evidence"][-1]["line"], 5)
        with patch("equivalence.rails_surface.subprocess.run", side_effect=OSError):
            report = self.scan()
            self.assertEqual(len(report["gaps"]), 2)
            self.assertNotIn("forms", report["surfaces"])

    def test_view_fragments_preserve_lines_and_ignore_comments(self):
        self.write(
            "engines/library/app/views/items/new.html.erb",
            """<%# cache "hidden_value" %>
<%= form_with model: @item do |form| %>
  <%= link_to t("hidden_value"), items_path %>
<% end %>
""",
        )
        groups = self.scan()["surfaces"]
        self.assertTrue(
            {"engines", "views", "forms", "helpers", "i18n"} <= groups.keys()
        )
        self.assertNotIn("cache", groups)
        self.assertEqual(groups["forms"]["evidence"][0]["line"], 2)
        self.assertEqual(groups["i18n"]["evidence"][0]["line"], 3)

    def test_components_and_path_signals(self):
        self.write(
            "app/services/process.rb",
            """class Process
          include ActiveSupport::Concern
          has_many_attached :hidden_value
          has_rich_text :hidden_value
          def call
            ReportJob.perform_later
            Note.send_report.deliver_later
            ActionMailbox::InboundEmail.process
            ActionCable.server.broadcast
          end
        end""",
        )
        self.write("config/importmap.rb", 'pin "@hotwired/turbo-rails"')
        for name in (
            "app/assets/stylesheets/app.css",
            "db/migrate/schema.rb",
            "config/puma.rb",
            "Rakefile",
            "lib/generators/demo.rb",
            "test/fixture.rb",
        ):
            self.write(name)
        groups = self.scan()["surfaces"]
        self.assertTrue(
            {
                "extensions",
                "storage",
                "rich_text",
                "jobs",
                "mailers",
                "mailboxes",
                "cable",
                "javascript",
                "hotwire",
                "assets",
                "schema",
                "deployment",
                "tasks",
                "generators",
                "testing",
            }
            <= groups.keys()
        )

    def test_dynamic_and_invalid_sources_have_gaps(self):
        self.write("app/services/receiver.rb", 'target.public_send("hidden_value")')
        self.write("app/views/items/show.html.erb", "<%= hidden_value")
        self.write("app/models/bad.rb", "class Broken <")
        self.write("app/models/no.rb").write_bytes(b"\xff")
        report = self.scan()
        self.assertIn("dynamic", report["surfaces"])
        self.assertEqual(len(report["gaps"]), 4)

    def test_no_execution_no_secret_or_test_content_no_symlink_traversal(self):
        self.write(
            "app/services/test.rb",
            """# belongs_to :hidden_value
File.write("hidden_value", "has_many")
"has_many_attached :hidden_value"
""",
        )
        for name in (
            "config/credentials/hidden_value.rb",
            "config/secrets.rb",
            ".env.rb",
        ):
            self.write(name, "target.public_send(:hidden_value)")
        self.write("spec/example_spec.rb", "target.public_send(:hidden_value)")
        target = self.write("vendor/source.rb", "target.public_send(:hidden_value)")
        (self.root / "linked.rb").symlink_to(target)
        (self.root / "linked").symlink_to(target.parent)
        report = self.scan()
        self.assertEqual(set(report["surfaces"]), {"testing"})
        self.assertEqual(len(report["gaps"]), 2)
        with self.assertRaises(Unsupported):
            rails_surface(self.root / "linked")

    def test_limit_and_empty_directory_do_not_claim_completeness(self):
        self.assertEqual(self.scan()["surfaces"], {})
        self.write(
            "one.rb", "perform_later(:hidden_value)\nperform_later(:hidden_value)"
        )
        self.write("two.rb", "has_many :hidden_value")
        with patch("equivalence.rails_surface._FILE_LIMIT", 1):
            report = self.scan()
            self.assertTrue(report["truncated"])
            self.assertNotIn("associations", report["surfaces"])
        with patch("equivalence.rails_surface._HIT_LIMIT", 1):
            report = self.scan()
            self.assertTrue(report["truncated"])
            self.assertEqual(report["surfaces"]["jobs"]["hits"], 2)
            self.assertEqual(len(report["surfaces"]["jobs"]["evidence"]), 1)

    def test_review_survives_when_features_are_enabled_indirectly(self):
        self.write("app/jobs/example.rb", "class Example < ApplicationJob; end")
        initial = self.scan()
        self.assertNotIn("jobs", initial["unobserved"])
        self.assertIn("mailboxes", initial["unobserved"])
        self.write("app/mailboxes/inbox.rb")
        updated = self.scan()
        self.assertNotIn("mailboxes", updated["unobserved"])
        self.assertEqual(
            updated["surfaces"]["mailboxes"]["review"],
            initial["unobserved"]["mailboxes"],
        )
