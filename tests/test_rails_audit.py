"""Fixed labels must measure candidates without granting credit for missing evidence."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from equivalence.model import Unsupported
from equivalence.rails_audit import _prism, source_accuracy
from equivalence.rails_work import rails_work

FILE = "app/controllers/boxes_controller.rb"
JOB = "app/jobs/pack_job.rb"
ROUTE = "GET /boxes/:id"


def label(group, *fact, expected=True):
    return {"group": group, "fact": list(fact), "expected": expected}


def observations():
    return {
        "endpoints": {
            ROUTE: {
                "route": {"action": "show"},
                "nodes": [
                    {"kind": "input", "label": "id"},
                    {"kind": "guard", "label": "flag"},
                ],
                "queries": [{"model": "Box", "operation": "find"}],
                "outputs": [
                    {
                        "field": "/size",
                        "paths": {"id": [0, 2, 3]},
                        "guard_inputs": ["flag"],
                    }
                ],
            }
        },
        "files": [FILE, JOB],
        "statuses": {
            FILE: [
                {"action": "show", "calls": [{"method": "head", "status": "gone"}]},
                {"action": "edit", "calls": [{"method": "head", "status": None}]},
                {"action": "update", "calls": []},
                {"action": "update", "calls": []},
            ]
        },
        "jobs": [{"target": "PackJob", "calls": [{"method": "run"}]}],
        "enqueues": [{"target": "PackJob", "file": FILE, "line": 8}],
        "batches": [
            {
                "name": "hourly",
                "line": 3,
                "target": "PackJob",
                "conditional": True,
                "definition": {"file": JOB, "line": 4},
            },
            {"name": "daily", "line": 8, "target": "OtherJob", "conditional": False},
        ],
        "unresolved": [["enqueues", FILE, 20]],
    }


class SourceAudit(unittest.TestCase):
    def test_diagnostic_limit_does_not_truncate_uncertainty(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        controller = root / FILE
        controller.parent.mkdir(parents=True)
        controller.write_text("factory.perform_later\n" * 257 + "Pack.perform_later\n")
        job = root / JOB
        job.parent.mkdir(parents=True)
        job.write_text("class Pack < ApplicationJob; def perform; end; end")
        config = root / "config"
        config.mkdir()
        (config / "recurring.yml").write_text(
            "production:\n  invalid: {class: Pack}\n  ok: {class: Pack, schedule: daily}\n"
        )
        report = rails_work(root)
        report.update(endpoints={}, statuses={})
        self.assertEqual(len(report["gaps"]), 256)
        labels = [
            label("enqueues", FILE, 256),
            label("enqueues", FILE, 257, expected=False),
            label("enqueues", FILE, 257, "Pack"),
            label("enqueues", FILE, 258, "Pack"),
            label("batches", "invalid", 2, "Pack", False),
        ]
        summary = source_accuracy(report, labels)["overall"]
        self.assertEqual(summary["unknown_positive"], 3)
        self.assertEqual(summary["unknown_negative"], 1)
        self.assertEqual(summary["tp"], 1)

    def test_skipped_job_sources_cannot_earn_negative_credit(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        jobs = root / "app/jobs"
        jobs.mkdir(parents=True)
        (jobs / "seen.rb").write_text(
            "class Seen < ApplicationJob; def perform; end; end"
        )
        (root / "app/controllers").mkdir()
        (root / "app/controllers/broken.rb").write_text("def")
        labels = [
            label("jobs", "Seen"),
            label("jobs", "Expected"),
            label("jobs", "Absent", expected=False),
        ]

        def score():
            report = rails_work(root)
            report.update(endpoints={}, statuses={})
            overall = source_accuracy(report, labels)["overall"]
            return [
                overall[k]
                for k in ("tp", "fn", "tn", "unknown_positive", "unknown_negative")
            ]

        # Unrelated controller gaps do not suppress job observations.
        self.assertEqual(score(), [1, 1, 1, 0, 0])
        skipped = jobs / "skipped.rb"
        for data in (b"class Expected", b"\xff"):
            skipped.write_bytes(data)
            self.assertEqual(score(), [1, 0, 0, 1, 1])
        skipped.unlink()
        outside = root / "external"
        outside.mkdir()
        (outside / "job.rb").write_text(
            "class Expected < ApplicationJob; def perform; end; end"
        )
        skipped.symlink_to(outside / "job.rb")
        self.assertEqual(score(), [1, 0, 0, 1, 1])
        skipped.unlink()
        (jobs / "nested").symlink_to(outside)
        self.assertEqual(score(), [1, 0, 0, 1, 1])

    def test_only_exact_labeled_candidates_are_scored(self):
        present = [
            label("input", ROUTE, "id"),
            label("query", ROUTE, "Box", "find"),
            label("output", ROUTE, "/size"),
            label("path", ROUTE, "id", "/size"),
            label("status", FILE, "show", "head", "gone"),
            label("jobs", "PackJob"),
            label("calls", "PackJob", "run"),
            label("enqueues", FILE, 8, "PackJob"),
            label("enqueues", FILE, 8),
            label("batches", "hourly", 3, "PackJob", True),
            label("batches", "PackJob"),
            label("definitions", "hourly", JOB, 4),
            label("definitions", "hourly"),
        ]
        absent = [
            label("input", ROUTE, "flag"),
            label("query", ROUTE, "Crate", "find"),
            label("output", ROUTE, "/flag"),
            label("path", ROUTE, "flag", "/size"),
            label("status", FILE, "show", "render", "gone"),
            label("jobs", "OtherJob"),
            label("calls", "PackJob", "print"),
            label("enqueues", FILE, 9),
            label("enqueues", FILE, 8, "OtherJob"),
            label("batches", "hourly", 3, "PackJob", False),
            label("definitions", "hourly", JOB, 5),
        ]
        expected = present + [dict(t, expected=False) for t in absent]
        score = source_accuracy(observations(), expected)
        self.assertEqual(score["mistakes"], [])
        self.assertEqual(score["overall"]["tp"], len(present))
        self.assertEqual(score["overall"]["tn"], len(absent))
        self.assertEqual(score["groups"]["path"]["false_positive_rate"]["value"], 0)

    def test_unscanned_scopes_and_ambiguous_calls_are_unknown(self):
        labels = [
            label("input", "GET /missing", "q"),
            label("status", FILE, "edit", "head", "ok"),
            label("status", FILE, "update", "head", "ok"),
            label("status", FILE, "new", "render", "created"),
            label("enqueues", FILE, 20),
            label("enqueues", "app/models/unknown.rb", 2),
            label("definitions", "daily"),
            label("calls", "MissingJob", "call"),
        ]
        score = source_accuracy(observations(), labels)
        self.assertEqual(score["overall"]["unknown_positive"], len(labels))
        self.assertEqual(score["overall"]["recall"]["value"], 0)
        self.assertTrue(all(error["actual"] is None for error in score["mistakes"]))
        with patch(
            "equivalence.rails_audit.subprocess.run", side_effect=FileNotFoundError
        ):
            gaps = []
            self.assertFalse(_prism({FILE: ""}, gaps))
        self.assertTrue(any("Prism" in gap["reason"] for gap in gaps))

    def test_uncertainty_is_scoped_to_the_unresolved_candidate(self):
        data = observations()
        data["unresolved"].extend(
            [
                ["enqueues", FILE, 8],
                ["jobs", "DraftJob"],
                ["batches", "extra"],
            ]
        )
        labels = [
            label("enqueues", FILE, 8, "PackJob"),
            label("enqueues", FILE, 8, "DraftJob"),
            label("jobs", "DraftJob"),
            label("batches", "extra", 2, "PackJob", True),
        ]
        score = source_accuracy(data, labels)
        self.assertEqual(score["overall"]["tp"], 1)
        self.assertEqual(score["overall"]["unknown_positive"], 3)

    def test_incorrect_labels_cannot_change_predictions_or_hide_misses(self):
        score = source_accuracy(
            observations(),
            [
                label("jobs", "PackJob", expected=False),
                label("jobs", "Missing", expected=False),
                label("jobs", "Another", expected=False),
                label("jobs", "Unseen"),
                label("calls", "Unknown", "run"),
                label("calls", "Unseen", "run", expected=False),
                label("calls", "PackJob", "run"),
            ],
        )
        overall = score["overall"]
        self.assertEqual(
            [
                overall[k]
                for k in (
                    "tp",
                    "tn",
                    "fp",
                    "fn",
                    "unknown_positive",
                    "unknown_negative",
                )
            ],
            [1, 2, 1, 1, 1, 1],
        )
        self.assertEqual(overall["false_positive_rate"]["value"], 1 / 3)
        self.assertEqual(overall["recall"]["value"], 1 / 3)
        self.assertEqual(len(score["mistakes"]), 4)

    def test_reject_duplicate_malformed_or_contradictory_labels(self):
        item = label("jobs", "PackJob")
        for bad in (
            [],
            [item, item],
            [item, dict(item, expected=False)],
            [dict(item, expected=1)],
            [label("typo", "k")],
            [label("calls", "id")],
            [label("enqueues", FILE, True)],
            [label("batches", "hourly", 3, "PackJob", 1)],
            [label("definitions", "name", FILE, 0)],
        ):
            with self.subTest(bad=bad), self.assertRaises(Unsupported):
                source_accuracy(observations(), bad)
