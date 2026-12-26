"""Runtime evidence only applies to the exact source site that ran."""

import tempfile
import unittest
from pathlib import Path

from equivalence.dispatch import complete_dispatch, reconcile_dispatch, resolved
from equivalence.rails_surface import rails_surface


def capture(*events, complete=True):
    return {"dispatch": {"complete": complete, "gaps": [], "events": list(events)}}


class Dispatch(unittest.TestCase):
    def scan(self, source="x.public_send(name)\ny.public_send(name)"):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / "app").mkdir()
        (root / "app/thing.rb").write_text(source)
        return rails_surface(root)

    def setUp(self):
        self.report = self.scan()
        self.event = dict(
            self.report["dynamic_sites"][0], receiver="Formatter", target="show"
        )

    def test_coverage_requires_all_four_conditions(self):
        self.assertTrue(resolved(True, True, 1, 0))
        self.assertFalse(resolved(False, True, 1, 0))
        self.assertFalse(resolved(True, False, 1, 0))
        self.assertFalse(resolved(True, True, 0, 0))
        self.assertFalse(resolved(True, True, 1, 1))

    def test_exact_site_only_and_each_target_counted(self):
        first = capture(self.event, self.event)
        second = capture(dict(self.event, target="alternate"))
        for envelope in (
            {"graphs": {"a": first, "b": second}},
            {"endpoints": [{"execution": [first, {}]}, {"execution": [second, {}]}]},
            {"trial": {"rails": {"request": first, "0": second}}},
        ):
            result = reconcile_dispatch(self.report, envelope)
            self.assertEqual(len(result["gaps"]), 1)
            self.assertEqual(result["gaps"][0]["line"], 2)
            summary = result["dispatch"]
            self.assertEqual(summary["observed"], 1)
            self.assertEqual(summary["unresolved"], 1)
            self.assertEqual(
                [(target["target"], target["count"]) for target in summary["targets"]],
                [("alternate", 1), ("show", 2)],
            )
        self.assertEqual(len(self.report["gaps"]), 2)

    def test_same_line_different_selectors_are_ambiguous(self):
        report = self.scan("item.send(:one); item.public_send(:two)")
        self.assertEqual(len(report["dynamic_sites"]), 2)
        event = dict(self.event, **report["dynamic_sites"][0])
        result = reconcile_dispatch(report, capture(event))
        self.assertEqual(result["dispatch"]["unresolved"], 2)
        self.assertEqual(result["dispatch"]["observed"], 0)

    def test_incomplete_stale_and_empty_streams_cannot_clear_gaps(self):
        for data in [
            capture(),
            capture(self.event, complete=False),
            {"graphs": {"first": capture(self.event), "second": {}}},
            {"endpoints": [{"execution": [{}, capture(self.event)]}]},
            {"trial": {"http": {"body": capture(self.event)}}},
            {},
        ]:
            result = reconcile_dispatch(self.report, data)
            self.assertEqual(result["dispatch"]["observed"], 0)
            self.assertGreaterEqual(len(result["gaps"]), 2)
        for changed in [
            {"source_sha256": "0" * 64},
            {"line": 8},
            {"signal": "send"},
            {"file": "app/other.rb"},
        ]:
            data = capture(self.event, dict(self.event, **changed))
            result = reconcile_dispatch(self.report, data)
            self.assertEqual(result["dispatch"]["observed"], 0)
            self.assertIn(
                "unmatched or stale dispatch evidence", result["dispatch"]["gaps"]
            )

    def test_malformed_or_failed_observation(self):
        valid = capture(self.event)["dispatch"]
        self.assertTrue(complete_dispatch(valid))
        for change in [
            {"file": "../outside.rb"},
            {"source_sha256": "x"},
            {"line": True},
            {"signal": "eval"},
            {"signal": []},
            {"target": " "},
            {"failed": True},
            {"receiver": None},
        ]:
            self.assertFalse(
                complete_dispatch(capture(dict(self.event, **change))["dispatch"])
            )
        for stream in [
            None,
            [],
            dict(valid, complete=1),
            dict(valid, gaps=["unresolved"]),
            dict(valid, events=[self.event] * 4097),
        ]:
            self.assertFalse(complete_dispatch(stream))
