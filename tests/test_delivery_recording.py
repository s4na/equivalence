"""An isolated receiver must cover a whole case without certifying other effects."""

import unittest
from copy import deepcopy
from unittest.mock import patch

from test_delivery import HOOK, MAIL, controls, mail, post
from test_rails_evidence import sample

from equivalence.delivery import receiver
from equivalence.flows import compare_case
from equivalence.model import Unsupported
from equivalence.recording import _observe_delivery, record_cases


def notice(name):
    return {
        "name": name,
        "family": name.split(".")[-1],
        "effect": True,
        "failed": False,
    }


def delivered():
    record = sample()
    record["rails"]["request"]["notifications"] = {
        "events": [notice("process.action_mailer"), notice("deliver.action_mailer")],
        "complete": False,
        "gaps": ["external_effect"],
    }
    with receiver([MAIL]) as sink:
        ack = controls(sink)
        mail(sink, MAIL)
        sink.seal(ack)
    record["delivery"] = sink.report()
    return record


class RecordedDelivery(unittest.TestCase):
    def test_positive_receipts_close_only_the_mail_gap(self):
        left = delivered()
        right = deepcopy(left)
        right.pop("rails")
        original = deepcopy(left)
        result = compare_case(left, right, required=["delivery"])
        self.assertEqual(result["result"], "match", result)
        self.assertEqual(left, original)
        for change in (
            lambda e: e.update(complete=True),
            lambda e: e["events"][0].update(failed=True),
            lambda e: e["events"].pop(0),
            lambda e: e["events"].extend(deepcopy(e["events"])),
            lambda e: e["events"].append(notice("broadcast.action_cable")),
            lambda e: e["gaps"].append("unverified"),
        ):
            row = deepcopy(left)
            change(row["rails"]["request"]["notifications"])
            self.assertEqual(compare_case(row, right)["result"], "unknown", row)
        left["rails"]["request"]["dispatch"] = {
            "complete": False,
            "events": [],
            "gaps": ["stale"],
        }
        self.assertEqual(compare_case(left, right)["result"], "unknown")
        right["http"]["status"] = 409
        self.assertEqual(compare_case(left, right)["result"], "different")

    def test_other_transport_or_missing_evidence_cannot_clear_mail(self):
        left = delivered()
        with receiver([HOOK]) as sink:
            ack = controls(sink)
            post(sink, HOOK)
            sink.seal(ack)
        left["delivery"] = sink.report()
        self.assertEqual(compare_case(left, left)["result"], "unknown")
        right = sample()
        missing = compare_case(right, right, required=["delivery"])
        self.assertEqual(missing["layers"]["delivery"]["result"], "unknown")
        self.assertEqual(compare_case(left, right)["result"], "unknown")
        left["delivery"]["received"] = ["invalid"]
        self.assertEqual(compare_case(left, left)["result"], "unknown")

    def test_wrong_delivery_is_a_difference_even_when_shared(self):
        row = sample()
        with receiver([HOOK]) as sink:
            sink.seal(controls(sink))
        row["delivery"] = sink.report()
        row["issues"]["delivery"] = "missing confirmation"
        result = compare_case(row, row)
        self.assertEqual(result["result"], "different")
        self.assertEqual(result["impact"], "behavior")
        self.assertIn("delivery", result["gaps"])

    def test_window_spans_children_and_checks_each_acknowledgement(self):
        for outcome in ("ok", "bad-token", "unobserved", "unfinished", "extra"):
            with receiver([HOOK]) as sink:
                ack = controls(sink)
                initial = dict(ack)
                if outcome == "bad-token":
                    initial["token"] = "stale"
                if outcome == "extra":
                    initial["receipts"] = []
                observe = _observe_delivery(sink, drain_jobs=outcome != "unobserved")
                message = observe(
                    lambda _, initial=initial: {"delivery": initial, "jobs": [{}]}, {}
                )
                self.assertNotIn("delivery", message)
                post(sink, HOOK)
                if outcome not in ("unobserved", "unfinished"):
                    observe(lambda _, ack=ack: {"delivery": ack, "jobs": []}, {})
            self.assertEqual(
                sink.report()["result"],
                "match" if outcome == "ok" else "unknown",
                outcome,
            )

    def test_all_case_expectations_checked_before_opening_fixtures(self):
        request = {"method": "POST", "path": "/notify"}
        cases = {"ok": request, "bad": request}
        for expectations in (
            {"ok": []},
            {"ok": [], "bad": [{}]},
            {"bad": None, "ok": [HOOK]},
        ):
            with patch("equivalence.recording.mysql_reader") as reader:
                with self.assertRaises(Unsupported):
                    record_cases(cases, "driver", "mysql", deliveries=expectations)
                reader.assert_not_called()
