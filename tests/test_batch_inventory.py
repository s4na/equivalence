"""Static batch pairing on inert lexical fixtures."""

import json
import tempfile
import unittest
from pathlib import Path

from equivalence.batch_inventory import inventory_batches
from equivalence.batches import descriptor
from equivalence.model import Unsupported


class BatchInventory(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.rails, self.go = root / "rails", root / "go"
        self.rails.mkdir()
        self.go.mkdir()

    def write(self, filename, source):
        path = (
            self.go if filename.endswith((".go", "go.mod")) else self.rails
        ) / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)
        return path

    def scan(self, **options):
        report = inventory_batches(self.rails, self.go, **options)
        self.assertEqual(json.loads(json.dumps(report)), report)
        return report

    def test_endless_method_can_be_a_batch_loop(self):
        self.write(
            "app/jobs/items.rb",
            """class ItemsJob < ApplicationJob
              def perform = Item.find_each(batch_size: 10) { |item| item.update!(ready: true) }
            end""",
        )
        job = self.scan()["left"]["entries"][0]
        self.assertEqual(
            job["loops"],
            [{"line": 2, "method": "find_each", "options": {"batch_size": 10}}],
        )
        self.assertEqual(
            [access["operation"] for access in job["accesses"]], ["select", "update"]
        )

    def test_match_renamed_jobs_by_operations_and_export_template(self):
        self.write(
            "app/jobs/refresh.rb",
            """
            class RefreshJob < ApplicationJob
              def perform
                Entry.where(valid: false).in_batches(of: 24).update_all(valid: true)
              end
            end
        """,
        )
        self.write(
            "runner.go",
            """package runner
            func Adjust(ctx context.Context) {
              db.QueryContext(ctx, "SELECT id FROM entries")
              db.Exec(`UPDATE entries SET valid = 1`)
            }
        """,
        )
        self.write(
            "main.go",
            """package runner
            func register() { queue.RegisterTask("daily", Adjust) }
        """,
        )
        result = self.scan()
        self.assertEqual(
            result["pairs"], [{"left": 0, "right": 0, "evidence": ["operations"]}]
        )
        self.assertEqual(result["batches"], {"daily": {"kind": "daily", "args": []}})
        self.assertTrue(descriptor(result["batches"]["daily"]))
        task = result["left"]["entries"][0]
        self.assertEqual(
            task["loops"], [{"line": 4, "method": "in_batches", "options": {"of": 24}}]
        )
        self.assertEqual(
            task["accesses"],
            [
                {"operation": "select", "model": "Entry"},
                {"operation": "update", "model": "Entry"},
            ],
        )
        handler = result["right"]["entries"][0]
        self.assertEqual(handler["file"], "runner.go")
        self.assertEqual(handler["registration"]["file"], "main.go")

    def test_callbacks_loops_and_dynamic_options(self):
        self.write(
            "app/jobs/items.rb",
            """
            class ApplicationJob < ActiveJob::Base
              before_enqueue :validate
            end
            class IndexJob < ApplicationJob
              after_perform :notify
              around_perform { |job, action| action.call }
              def perform
                Item.find_each(batch_size: 12, cursor: [:date, :id], order: [:desc, :asc], start: min) { |row| submit(row) }
                Item.find_in_batches(finish: [1_000, 2]) { |group| publish(group) }
                def another; Other.delete_all; end
              end
            end
        """,
        )
        left = self.scan()["left"]
        self.assertEqual(len(left["entries"]), 1)
        entry = left["entries"][0]
        self.assertEqual(
            [h["hook"] for h in entry["callbacks"]],
            ["before_enqueue", "after_perform", "around_perform"],
        )
        self.assertEqual(
            entry["loops"][0]["options"],
            {
                "batch_size": 12,
                "cursor": ["date", "id"],
                "order": ["desc", "asc"],
                "start": None,
            },
        )
        self.assertEqual(entry["loops"][1]["method"], "find_in_batches")
        self.assertEqual(entry["loops"][1]["options"], {"finish": [1000, 2]})
        self.assertTrue(left["gaps"])
        self.assertNotIn("delete_all", [c["method"] for c in entry["calls"]])

    def test_detect_sidekiq_and_go_methods_ignore_non_workers(self):
        self.write(
            "app/workers/digest.rb",
            """
            module Mail
              class DigestWorker
                include Sidekiq::Job
                def perform; Sender.send_now; end
              end
            end
            class Preview
              def perform; unrelated.run; end
            end
        """,
        )
        self.write(
            "main.go",
            """package main
            func (w *MailDigestWorker) Work(ctx context.Context) { send() }
            func NewMailDigestWorker() {}
            func main(){ http.HandleFunc("GET /status", check) }
            func check() {}
        """,
        )
        report = self.scan()
        self.assertEqual(
            [job["kind"] for job in report["left"]["entries"]], ["sidekiq"]
        )
        self.assertEqual(
            [job["target"] for job in report["right"]["entries"]],
            ["MailDigestWorker.Work"],
        )
        self.assertEqual(
            report["pairs"], [{"left": 0, "right": 0, "evidence": ["name:mail_digest"]}]
        )
        self.assertEqual(report["batches"], {})

    def test_recurring_class_and_command_respect_environment(self):
        self.write(
            "app/jobs/job.rb",
            "class CheckJob < ApplicationJob; def perform; check!; end; end",
        )
        self.write(
            "app/models/ledger.rb",
            "class Ledger; def self.close; Row.delete_all; end; end",
        )
        self.write(
            "config/recurring.yml",
            """
            production:
              inspect:
                class: CheckJob
                schedule: every day
              archive:
                command: Ledger.close
                schedule: every month
            test: {}
        """,
        )
        self.write(
            "main.go",
            """package main
            func main() {
                mux.HandleFunc("inspect", func(){})
                jobs.RegisterJob("archive", func(){})
            }
        """,
        )
        report = self.scan()
        self.assertEqual(len(report["pairs"]), 2)
        self.assertEqual(set(report["batches"]), {"inspect", "archive"})
        self.assertEqual(
            [row["target"] for row in report["left"]["entries"]],
            ["CheckJob", "Ledger.close"],
        )
        self.assertEqual(self.scan(environment="test")["pairs"], [])
        with self.assertRaises(Unsupported):
            self.scan(environment="--help")

    def test_rake_namespace_and_cron(self):
        self.write(
            "lib/tasks/work.rake",
            """
            namespace :ledger do
              task close: :environment do
                Database.execute("DELETE FROM entries")
              end
            end
        """,
        )
        self.write(
            "main.go",
            """package main
            func main() {
                cron.AddFunc("0 12 * * *", func(){ db.Exec("DELETE FROM entries") })
            }
        """,
        )
        report = self.scan()
        self.assertEqual(report["left"]["entries"][0]["target"], "ledger:close")
        self.assertEqual(report["right"]["entries"][0]["kind"], "cron")
        self.assertEqual(len(report["pairs"]), 1)
        self.assertEqual(report["batches"], {})

    def test_ambiguous_both_directions(self):
        self.write(
            "app/jobs/one.rb", "class CloseJob < ApplicationJob; def perform; end; end"
        )
        self.write(
            "main.go",
            """package main
            func main(){
                mux.HandleFunc("close", func(){})
                mux.HandleFunc("close", func(){})
            }
        """,
        )
        report = self.scan()
        self.assertEqual(report["pairs"], [])
        self.assertEqual(report["batches"], {})
        self.assertEqual(report["ambiguous"], [{"left": 0, "right": [0, 1]}])
        self.write("main.go", "package main\nfunc RunCloseJob() {}")
        self.write("Rakefile", "task :close do; do_work; end")
        report = self.scan()
        self.assertEqual(report["pairs"], [])
        self.assertEqual(len(report["ambiguous"]), 2)

    def test_read_alone_or_wrong_operation_cannot_supply_identity(self):
        self.write(
            "app/jobs/task.rb",
            """
            class CheckJob < ApplicationJob
              def perform; Entry.find(1); end
            end
            class ExpireJob < ApplicationJob
              def perform; Entry.delete_all; end
            end
        """,
        )
        self.write(
            "main.go",
            """package main
            func LookupTask(){db.Query("SELECT * FROM entries")}
            func RaiseTask(){db.Exec("UPDATE entries SET n = 1")}
            func RemoveTask(){db.Exec("DELETE FROM flags")}
        """,
        )
        report = self.scan()
        self.assertEqual(report["pairs"], [])
        self.assertEqual(report["left_only"], [0, 1])
        self.assertEqual(report["right_only"], [0, 1, 2])

    def test_dynamic_and_unreadable_evidence(self):
        path = self.write(
            "other.rb", "class IndexJob < ApplicationJob; def perform; end; end"
        )
        (self.rails / "app/jobs").mkdir(parents=True)
        (self.rails / "app/jobs/alias.rb").symlink_to(path)
        self.write("app/jobs/broken.rb", "class Invalid <")
        self.write("ignored_test.go", "package main\nfunc ResetJob() {}")
        self.write(
            "main.go",
            """package main
            func main() {
                queue.RegisterTask(name, local)
                mux.HandleFunc("index", missing)
            }
            func ReadWorker() {db.Query(query)}
        """,
        )
        report = self.scan()
        self.assertEqual(report["left"]["entries"], [])
        self.assertEqual(len(report["left"]["gaps"]), 2)
        self.assertEqual(len(report["right"]["gaps"]), 3)
        self.assertEqual(len(report["right"]["entries"]), 1)
        self.assertEqual(report["batches"], {})

    def test_import_alias_and_ambiguous_key(self):
        self.write(
            "app/jobs/close.rb",
            "class CloseJob < ApplicationJob; def perform; end; end",
        )
        self.write("go.mod", "module example.invalid/queue\n")
        self.write("workers/app.go", "package workers\nfunc Commit() {}")
        source = """package main
            import w "example.invalid/queue/workers"
            func main() {
              jobs.RegisterTask("close", w.Commit)
            }
        """
        self.write("main.go", source)
        report = self.scan()
        self.assertEqual(
            [row["file"] for row in report["right"]["entries"]], ["workers/app.go"]
        )
        self.assertIn("close", report["batches"])
        self.write(
            "main.go", source + '\nfunc add(){ jobs.RegisterTask("close", missing) }'
        )
        report = self.scan()
        self.assertEqual(report["pairs"], [])
        self.assertEqual(report["batches"], {})
        self.assertTrue(report["ambiguous"])

        self.write(
            "main.go",
            source + '\nfunc extra(){ jobs.RegisterTask("close", w.Commit, opts) }',
        )
        report = self.scan()
        self.assertTrue(report["right"]["gaps"])
        self.assertTrue(report["ambiguous"])
        self.assertEqual(report["batches"], {})

    def test_cron_handlers_resolve_the_alias_in_each_registration_file(self):
        self.write("go.mod", "module example.invalid/queue\n")
        for name, frequency in [("daily", "@daily"), ("weekly", "@weekly")]:
            self.write(
                f"{name}/clock.go",
                f"package {name}\ntype Clock struct{{}}\nfunc (*Clock) Run() {{}}",
            )
            self.write(
                f"{name}.go",
                f'package main\nimport w "example.invalid/queue/{name}"\n'
                f'func {name}() {{ cron.AddJob("{frequency}", &w.Clock{{}}) }}',
            )
        report = self.scan()
        self.assertEqual(report["right"]["gaps"], [])
        self.assertEqual(
            [
                (row["file"], row["registration"]["value"])
                for row in report["right"]["entries"]
            ],
            [("daily/clock.go", "@daily"), ("weekly/clock.go", "@weekly")],
        )

    def test_renamed_workers_with_multiple_distinct_calls(self):
        self.write(
            "app/jobs/account.rb",
            """
            class ForwardJob < ApplicationJob
              def perform
                Records.fetch_recent
                Ledger.publish_summary!
              end
            end
        """,
        )
        self.write(
            "main.go",
            """package main
            func GatherWorker(){
                repo.FetchRecent()
                store.PublishSummary()
            }
            func PartialWorker(){repo.FetchRecent()}
        """,
        )
        report = self.scan()
        self.assertEqual(
            report["pairs"], [{"left": 0, "right": 0, "evidence": ["calls"]}]
        )
        self.assertEqual(report["right_only"], [1])

    def test_batch_block_variable_and_cron_job(self):
        self.write(
            "app/jobs/item.rb",
            """
            class ResetJob < ApplicationJob
              def perform
                Item.find_each { |item| item.update!(seen: true) }
                Item.in_batches { |group| group = Other.all; group.delete_all }
              end
            end
        """,
        )
        self.write(
            "main.go",
            """package main
            func (c *TestClock) Run() {
              db.Query("SELECT * FROM items")
              db.Exec("UPDATE items SET seen = TRUE")
            }
            func main() {cron.AddJob("@daily", &TestClock{})}
        """,
        )
        self.write("empty.go", "// just a comment")
        report = self.scan()
        self.assertEqual(
            [op["operation"] for op in report["left"]["entries"][0]["accesses"]],
            ["select", "update", "select"],
        )
        self.assertEqual(
            [op["target"] for op in report["right"]["entries"]], ["TestClock.Run"]
        )
        self.assertEqual(
            report["pairs"], [{"left": 0, "right": 0, "evidence": ["operations"]}]
        )

    def test_assigned_hook_needs_one_enqueue_and_a_matching_job_action(self):
        self.write(
            "app/jobs/ledger.rb",
            """
          class RefreshLedgerJob < ApplicationJob
            def perform; service.refresh_ledger!; end
          end
          class ReviewLedgerJob < ApplicationJob
            def perform; service.summarize; end
          end
          class FastJob < ApplicationJob
            def perform; service.save; end
          end
        """,
        )
        self.write(
            "main.go",
            """package main
          func configure(){
            store.RefreshLedger = func(){ q.Enqueue("fast", func(){ data.Apply() }) }
            store.ReviewLedger = func(){ q.Enqueue("low", func(){ data.Count() }) }
            other.RefreshLedger = func(){
              q.Enqueue("slow", func(){ data.Check() })
              q.Enqueue("fast", func(){ data.Check() })
            }
          }
        """,
        )
        report = self.scan()
        self.assertEqual(
            report["pairs"],
            [{"left": 0, "right": 0, "evidence": ["hook+call:refresh_ledger"]}],
        )
        self.assertEqual(report["left_only"], [1, 2])
        self.assertEqual(report["right_only"], [1, 2, 3])
        self.assertEqual(report["batches"], {})

    def test_enqueued_closures_are_not_standalone_and_http_paths_are_excluded(self):
        self.write(
            "app/jobs/work.rb",
            """
          class Ledger::PublishSummaryJob < ApplicationJob
            def perform; digest.publish; end
          end
          class Delivery::NoticeJob < ApplicationJob
            def perform; client.emit_notice; end
          end
          class ClearEntriesJob < ApplicationJob
            def perform; cleanup.clear; end
          end
        """,
        )
        self.write(
            "main.go",
            """package main
          func main() {
            pool.Enqueue("publish",func(ctx context.Context) error { return svc.Publish.Submit(ctx) })
            pool.Enqueue("notice",func(ctx context.Context) error { return svc.EmitNotice(ctx) })
            pool.Enqueue("clear",func(ctx context.Context) error { return svc.Erase(ctx) })
            pool.Enqueue("ignored", data)
            mux.HandleFunc("PATCH "+prefix+"/items", handle)
            mux.HandleFunc("/"+"list", handle)
          }
        """,
        )
        report = self.scan()
        self.assertEqual(report["right"]["gaps"], [])
        self.assertEqual(
            [e["kind"] for e in report["right"]["entries"]], ["enqueue"] * 3
        )
        self.assertEqual(
            [pair["evidence"] for pair in report["pairs"]],
            [["queue+call:publish"], ["queue+call:notice"]],
        )
        self.assertEqual(report["left_only"], [2])
        self.assertEqual(report["right_only"], [2])
        self.assertEqual(report["batches"], {})
