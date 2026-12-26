"""Static work inventory over synthetic, never-executed Rails sources."""

import tempfile
import unittest
from pathlib import Path

from equivalence.model import Unsupported
from equivalence.rails_work import rails_work


class RailsWork(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.root / "app").mkdir()

    def write(self, relative, source):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)
        return path

    def test_instance_handlers_and_calls_are_scoped(self):
        self.write(
            "app/jobs/print.rb",
            """
            class Print < Format
              def perform(page)
                page.lines.each { |line| emit(line) }
                def unrelated; internal.run; end
              end
              def backup; internal.store; end
            end
            class Format < ActiveJob::Base; end
            class Preview < Format
              def self.perform; end
            end
            class Pastime < Object
              def perform; raise; end
            end
            """,
        )
        report = rails_work(self.root)
        self.assertEqual([j["target"] for j in report["jobs"]], ["Print"])
        self.assertCountEqual(
            [c["method"] for c in report["jobs"][0]["calls"]], ["lines", "each", "emit"]
        )
        self.assertTrue(report["gaps"])

    def test_unresolved_or_dynamic_handlers_remain_gaps(self):
        self.write(
            "app/jobs/press.rb",
            """
            class Abstract < ApplicationJob
              define_method(:perform) { work }
            end
            class Press < ApplicationJob
              public def perform(proc); proc.(); end
            end
            class Screen < ApplicationJob; def perform; end; end
            class Screen; def perform; end; end
            """,
        )
        report = rails_work(self.root)
        self.assertEqual([j["target"] for j in report["jobs"]], ["Press"])
        self.assertEqual(report["jobs"][0]["calls"], [])
        self.assertCountEqual(
            report["unresolved"],
            [("jobs", "Abstract"), ("jobs", "Screen"), ("calls", "Press")],
        )
        self.assertCountEqual(
            [g["reason"] for g in report["gaps"]],
            ["dynamic job method", "reopened job class", "dynamic job call"],
        )

    def test_only_literal_deferred_jobs_resolve_in_scope(self):
        self.write(
            "app/jobs/package.rb",
            """
            class ApplicationJob < ActiveJob::Base; end
            class Pack < ApplicationJob; def perform; end; end
            module Parcel
              class Pack < ApplicationJob; def perform; end; end
            end
            """,
        )
        self.write(
            "app/models/request.rb",
            """
            module Parcel
              class Request
                def send_out
                  Pack.perform_later
                  ::Pack.set(wait: 2).perform_later(self)
                  Pack.perform_now(self)
                  # Pack.perform_later
                  text = "Pack.perform_later"
                  sender.deliver_later
                  unknown.perform_later
                end
              end
            end
            """,
        )
        report = rails_work(self.root)
        self.assertEqual(
            [(r["line"], r["target"]) for r in report["enqueues"]],
            [(5, "Parcel::Pack"), (6, "Pack")],
        )
        self.assertEqual([g["line"] for g in report["gaps"]], [11])

    def test_bulk_requires_constructor_and_unmodified_binding(self):
        self.write(
            "app/jobs/press.rb", "class Press < ApplicationJob; def perform; end; end"
        )
        self.write(
            "app/controllers/sheets_controller.rb",
            """
            class SheetsController
              def create
                pack = pages.map { |page| Press.new(page) }
                ActiveJob.perform_all_later(pack)
                pack = Press.new
                pack.clear
                ActiveJob.perform_all_later(pack)
                ActiveJob.perform_all_later([Press.new, Press.new])
                ActiveJob.perform_all_later([Press.build])
                Other.perform_all_later(Press.new)
              end
            end
            """,
        )
        report = rails_work(self.root)
        self.assertEqual([r["line"] for r in report["enqueues"]], [5, 9, 9])
        self.assertEqual([r["line"] for r in report["gaps"]], [8, 10])

    def test_keep_the_known_target_of_a_partially_resolved_batch(self):
        self.write(
            "app/jobs/press.rb", "class Press < ApplicationJob; def perform; end; end"
        )
        self.write(
            "app/models/export.rb",
            "ActiveJob.perform_all_later(Press.new, factory.new)",
        )
        result = rails_work(self.root)
        self.assertEqual([row["target"] for row in result["enqueues"]], ["Press"])
        self.assertEqual(
            [g["reason"] for g in result["gaps"]], ["unresolved enqueue target"]
        )

    def test_recurring_sources_follow_selected_environment_without_evaluating_erb(self):
        self.write(
            "app/jobs/scan.rb", "class Scan < ApplicationJob; def perform; end; end"
        )
        self.write(
            "app/models/ledger.rb",
            """class Ledger < ApplicationRecord
  def self.summarize(limit:); end
  def summarize; end
end
""",
        )
        self.write(
            "config/recurring.yml",
            """<% require_relative 'missing' %>
production: &live
  scan:
    class: Scan
    schedule: every minute
<% if raise('never evaluate') %>
  summary:
    command: 'Ledger.summarize(limit: 10)'
    schedule: every hour
<% end %>
preview: *live
test:
  other:
    command: Ledger.preview
    schedule: every week
""",
        )
        production = rails_work(self.root)
        self.assertEqual(production["gaps"], [])
        self.assertEqual(
            rails_work(self.root, "preview")["batches"], production["batches"]
        )
        self.assertEqual(
            [
                (
                    r["name"],
                    r["target"],
                    r["kind"],
                    r["conditional"],
                    r["line"],
                    r.get("definition"),
                )
                for r in production["batches"]
            ],
            [
                (
                    "scan",
                    "Scan",
                    "class",
                    False,
                    4,
                    {"file": "app/jobs/scan.rb", "line": 1},
                ),
                (
                    "summary",
                    "Ledger.summarize",
                    "command",
                    True,
                    8,
                    {"file": "app/models/ledger.rb", "line": 2},
                ),
            ],
        )
        self.assertEqual(
            [r["name"] for r in rails_work(self.root, "test")["batches"]], ["other"]
        )
        self.assertRaises(Unsupported, rails_work, self.root, "../preview")

    def test_command_definition_can_come_from_an_included_concern(self):
        self.write(
            "app/models/ledger.rb",
            "class Ledger < ApplicationRecord; include Summaries; end",
        )
        concern = self.write(
            "app/models/ledger/summaries.rb",
            """
            module Ledger::Summaries
              extend ActiveSupport::Concern
              class_methods do
                def summarize; end
              end
            end
            """,
        )
        self.write(
            "config/recurring.yml",
            "production: {x: {command: Ledger.summarize, schedule: daily}}",
        )
        result = rails_work(self.root)
        self.assertEqual(
            [b.get("definition") for b in result["batches"]],
            [{"file": str(concern.relative_to(self.root)), "line": 5}],
        )

    def test_unknown_is_distinct_from_absent_task(self):
        self.write("app/models/printer.rb", "class Printer; def finish; end; end")
        self.write(
            "config/recurring.yml",
            """
production:
  bad: {class: Scan, command: Printer.finish, schedule: weekly}
  dynamic: {class: '<%= choose %>', schedule: weekly}
  expression: {command: 'Printer.finish; Printer.other', schedule: weekly}
  missing: {class: Scan}
  dispatch: {command: "Printer.public_send(task)", schedule: weekly}
  valid: {command: Printer.finish, schedule: weekly}
""",
        )
        report = rails_work(self.root)
        self.assertEqual([b["name"] for b in report["batches"]], ["valid"])
        self.assertNotIn("definition", report["batches"][0])
        self.assertEqual(len(report["gaps"]), 6)

    def test_alias_loop_duplicate_key_or_invalid_template_is_not_a_schedule(self):
        for text in (
            "production: &a {a: *a}",
            "production: {x: {class: A, class: B, schedule: hourly}}",
            "production: {x: {class: A, schedule: hourly}}\n<% if enabled %>\n",
        ):
            with self.subTest(text=text):
                self.write("config/recurring.yml", text)
                result = rails_work(self.root)
                self.assertEqual(result["batches"], [])
                self.assertTrue(result["gaps"])

    def test_directory_and_file_symlinks_are_skipped(self):
        outside = self.write(
            "other/run.rb", "class Run < ApplicationJob; def perform; end; end"
        )
        (self.root / "app/jobs").symlink_to(outside.parent)
        schedule = self.write(
            "other/schedule.yml", "production: {x: {class: A, schedule: hourly}}"
        )
        (self.root / "config").mkdir()
        (self.root / "config/recurring.yml").symlink_to(schedule)
        report = rails_work(self.root)
        self.assertEqual(report["jobs"], [])
        self.assertEqual(report["batches"], [])
        self.assertEqual(len(report["gaps"]), 2)
