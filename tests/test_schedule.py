"""Independent controls for delayed fills on a single cache slot."""

import unittest
from itertools import permutations

from equivalence.schedule import assess, orders


class ScheduleTest(unittest.TestCase):
    def test_complete_orders_and_stale_witnesses(self):
        for retry in (False, True):
            writer = ["commit", "invalidate"] + (["retry"] if retry else [])
            steps = writer + ["read", "fill"]
            expected = [
                list(row)
                for row in permutations(steps)
                if row.index("read") < row.index("fill")
                and [event for event in row if event in writer] == writer
            ]
            actual = orders(retry=retry)
            self.assertCountEqual(actual, expected)
            for warm in (False, True):
                stale = []
                for events in actual:
                    results = {
                        value: assess(
                            events,
                            warm=warm,
                            retry=retry,
                            before=0,
                            after=1,
                            cached=value,
                        )
                        for value in (None, 0, 1)
                    }
                    self.assertEqual(list(results.values()).count("unknown"), 2)
                    if results[0] == "violation":
                        stale.append(events)
                    else:
                        self.assertIn("match", results.values())
                        self.assertEqual(results[0], "unknown")
                self.assertEqual(stale, [] if warm else [["read", *writer, "fill"]])

    def test_late_retry_prevents_the_stale_value_surviving(self):
        trace = ["read", "commit", "invalidate", "fill", "retry"]
        kwargs = {"warm": False, "retry": True, "before": 9, "after": 4}
        self.assertEqual(assess(trace, cached=None, **kwargs), "match")
        self.assertEqual(assess(trace, cached=9, **kwargs), "unknown")
        for events in (
            None,
            trace[:-1],
            trace + ["retry"],
            trace[::-1],
            ["read"] + trace,
        ):
            self.assertEqual(assess(events, cached=None, **kwargs), "unknown")

    def test_invalid_versions_are_not_interpreted_as_hits(self):
        kwargs = {
            "events": ["commit", "invalidate", "read", "fill"],
            "before": 0,
            "after": 1,
            "cached": 1,
            "warm": False,
            "retry": False,
        }
        self.assertEqual(assess(**kwargs), "match")
        for bad in (
            {"before": False},
            {"after": None},
            {"after": 0},
            {"cached": True},
            {"cached": None},
            {"cached": 2},
            {"warm": 1},
            {"retry": 0},
            {"before": -1},
        ):
            self.assertEqual(assess(**{**kwargs, **bad}), "unknown")
