"""An observed callback is not an application difference or proof of delivery."""

import unittest
from copy import deepcopy

from equivalence.flows import compare_case
from equivalence.recording import Sample, _Target
from equivalence.services import service_capture


def trace():
    return {
        "notifications": {
            "complete": True,
            "gaps": [],
            "events": [
                {
                    "name": "sql.active_record",
                    "family": "active_record",
                    "failed": False,
                    "effect": False,
                }
            ],
        },
        "callbacks": {
            "complete": True,
            "events": [
                {
                    "chain": "save",
                    "kind": "before",
                    "method": "prepare",
                    "after_sql": 0,
                    "after_jobs": 0,
                },
                {
                    "chain": "commit",
                    "kind": "after",
                    "method": "publish",
                    "after_sql": 1,
                    "after_jobs": 0,
                },
            ],
        },
    }


def sample():
    state = {"items": {}}
    return Sample(
        {"method": "GET", "path": "/items"},
        {
            "http": {"status": 200, "body": {}},
            "sql": [{"sql": "SELECT 1", "args": []}],
            "rails": trace(),
        },
        state,
        state,
    ).record()


class RailsEvidence(unittest.TestCase):
    def test_captured_callback_names_do_not_constrain_other_languages(self):
        left = sample()
        right = deepcopy(left)
        right.pop("rails")
        result = compare_case(left, right)
        self.assertEqual(result["result"], "match")
        self.assertEqual(result["rails"]["left"]["request"], trace())

    def test_external_or_unrecognized_effects_cannot_pass_as_diagnostics(self):
        for name in (
            "deliver.action_mailer",
            "custom",
            "broadcast.action_cable",
            "enqueue.active_job",
            "service_upload.active_storage",
        ):
            left = sample()
            event = left["rails"]["request"]["notifications"]["events"][0]
            event.update(name=name, family=name.split(".")[-1])
            self.assertEqual(compare_case(left, left)["result"], "unknown")

    def test_bad_evidence_does_not_hide_an_http_difference(self):
        for change in (
            lambda c: c["notifications"].update(complete=False),
            lambda c: c["notifications"].update(gaps=["unknown_event"]),
            lambda c: c["notifications"]["events"][0].update(failed=True),
            lambda c: c["notifications"]["events"][0].update(effect=True),
            lambda c: c["callbacks"].update(complete=False),
            lambda c: c["callbacks"]["events"][0].update(after_sql=2),
            lambda c: c["callbacks"]["events"][0].update(after_jobs=1),
            lambda c: c["callbacks"]["events"][1].update(after_jobs=1),
            lambda c: c["callbacks"]["events"].reverse(),
        ):
            a, b = sample(), sample()
            change(a["rails"]["request"])
            self.assertEqual(compare_case(a, b)["result"], "unknown", a)
            b["http"]["status"] = 409
            self.assertEqual(compare_case(a, b)["result"], "different")

    def test_worker_trace_keeps_job_index_without_comparing_filter_names(self):
        def execute(message):
            return {
                "id": message["job"]["id"],
                "token": message["token"],
                "status": "completed",
                "sql": [{"sql": "SELECT 1", "args": []}],
                "jobs": [],
                "rails": trace(),
            }

        with service_capture() as capture:
            row = _Target(execute, lambda: {"items": {}}, capture, None, 1).batch(
                {"kind": "send", "args": []}
            )
        other = deepcopy(row)
        other.pop("rails")
        self.assertEqual(compare_case(row, other)["result"], "match")
        row["rails"]["0"]["notifications"]["complete"] = False
        self.assertEqual(compare_case(row, other)["result"], "unknown")
