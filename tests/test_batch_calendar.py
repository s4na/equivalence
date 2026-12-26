"""Check schedule comparisons against explicit UTC instants at calendar boundaries."""

import json
import unittest

from equivalence.batch_calendar import compare_calendar
from equivalence.batches import descriptor


def rule(schedule, zone="UTC", **policies):
    return {"schedule": schedule, "zone": zone, **policies}


def calendar(left, right, start="2024-02-28T00:00Z", end="2024-03-02T00:00Z"):
    return {
        "kind": "recalculate",
        "args": {"bucket": 3},
        "start": start,
        "end": end,
        "left": left,
        "right": right,
    }


class BatchCalendar(unittest.TestCase):
    def test_local_midnight_crosses_day_and_month(self):
        spec = calendar(rule("every day at 12am", "Asia/Tokyo"), rule("0 15 * * *"))
        report = compare_calendar(spec)
        self.assertEqual(report["result"], "match")
        self.assertEqual(
            report["shared"],
            ["2024-02-28T15:00:00Z", "2024-02-29T15:00:00Z", "2024-03-01T15:00:00Z"],
        )
        self.assertEqual(spec["args"], {"bucket": 3})

    def test_month_end_differs_from_day_31_and_feeds_both_workers(self):
        spec = calendar(
            rule("30 23 L * *"),
            rule("30 23 31 * *"),
            "2024-01-01T00:00Z",
            "2024-05-01T00:00Z",
        )
        report = compare_calendar(spec)
        self.assertEqual(report["result"], "different")
        self.assertEqual(
            report["shared"], ["2024-01-31T23:30:00Z", "2024-03-31T23:30:00Z"]
        )
        self.assertEqual(
            report["left_only"], ["2024-02-29T23:30:00Z", "2024-04-30T23:30:00Z"]
        )
        self.assertEqual(report["right_only"], [])
        cases = list(json.loads(json.dumps(report["batches"])).values())
        self.assertEqual(len(cases), 4)
        self.assertTrue(all(map(descriptor, cases)))
        self.assertEqual(
            cases[1],
            {
                "kind": "recalculate",
                "args": {"bucket": 3, "as_of": "2024-02-29T23:30:00Z"},
            },
        )

    def test_equal_counts_can_hide_distinct_instants(self):
        spec = calendar(
            rule("every day at 12:30 pm"),
            rule("31 12 * * *"),
            "2024-02-28T12:30Z",
            "2024-02-29T12:30Z",
        )
        report = compare_calendar(spec)
        self.assertEqual(report["result"], "different")
        self.assertEqual(report["left_only"], ["2024-02-28T12:30:00Z"])
        self.assertEqual(report["right_only"], ["2024-02-28T12:31:00Z"])
        self.assertEqual(report["shared"], [])

    def test_half_hour_offset_and_explicit_month(self):
        spec = calendar(rule("0 0 1 3 *", "Asia/Kolkata"), rule("30 18 29 2 *"))
        report = compare_calendar(spec)
        self.assertEqual(report["shared"], ["2024-02-29T18:30:00Z"])

    def test_weekday_ranges_steps_and_sunday_aliases(self):
        spec = calendar(
            rule("*/30 1-3/2 * * 0"),
            rule("0,30 1,3 * * 7"),
            "2024-03-02T00:00Z",
            "2024-03-05T00:00Z",
        )
        report = compare_calendar(spec)
        self.assertEqual(report["result"], "match")
        self.assertEqual(
            report["shared"],
            [
                "2024-03-03T01:00:00Z",
                "2024-03-03T01:30:00Z",
                "2024-03-03T03:00:00Z",
                "2024-03-03T03:30:00Z",
            ],
        )

    def test_nonexistent_hour_needs_a_policy(self):
        spec = calendar(
            rule("every day at 02:30", "America/New_York"),
            rule("30 7 * * *"),
            "2024-03-09T00:00Z",
            "2024-03-12T00:00Z",
        )
        self.assertEqual(compare_calendar(spec)["result"], "unknown")
        spec["left"]["gap"] = "skip"
        report = compare_calendar(spec)
        self.assertEqual(report["result"], "different")
        self.assertEqual(report["shared"], ["2024-03-09T07:30:00Z"])
        self.assertEqual(report["left_only"], ["2024-03-11T06:30:00Z"])
        self.assertEqual(
            report["right_only"], ["2024-03-10T07:30:00Z", "2024-03-11T07:30:00Z"]
        )

    def test_repeated_hour_selects_real_instants_before_clipping(self):
        spec = calendar(
            rule("30 1 * * *", "America/New_York"),
            rule("30 1 * * *", "America/New_York", fold="second"),
            "2024-11-03T00:00Z",
            "2024-11-04T00:00Z",
        )
        self.assertEqual(compare_calendar(spec)["result"], "unknown")
        spec["left"]["fold"] = "both"
        report = compare_calendar(spec)
        self.assertEqual(report["shared"], ["2024-11-03T06:30:00Z"])
        self.assertEqual(report["left_only"], ["2024-11-03T05:30:00Z"])
        before_second = compare_calendar({**spec, "end": "2024-11-03T06:30Z"})
        self.assertEqual(before_second["shared"], [])
        self.assertEqual(before_second["left_only"], ["2024-11-03T05:30:00Z"])
        spec["left"]["fold"] = "first"
        spec["start"] = "2024-11-03T06:00Z"
        clipped = compare_calendar(spec)
        self.assertEqual(clipped["right_only"], ["2024-11-03T06:30:00Z"])
        self.assertEqual(clipped["shared"], [])

    def test_empty_window_evidence_or_malformed_specs_never_match(self):
        daily = rule("0 0 * * *")
        absent = rule("0 0 31 2 *")
        base = calendar(daily, daily)
        for spec in (
            None,
            {},
            calendar(absent, absent),
            {**base, "start": "2024-02-28T00:00"},
            {**base, "end": base["start"]},
            {**base, "end": "2026-02-28T00:00Z"},
            {**base, "args": {"as_of": None}},
            {**base, "args": []},
            {**base, "kind": " "},
            {**base, "time_zone": "UTC"},
            calendar(rule("* * * * *"), daily),
            calendar(rule("0 0 * * *", "Invalid/Zone"), daily),
            calendar(rule("0 0 * * *", gap="other"), daily),
            calendar(rule("0 0 * * *", fold="other"), daily),
            calendar({"schedule": "0 0 * * *"}, daily),
            *(
                calendar(rule(text), daily)
                for text in (
                    "*/0 * * * *",
                    "0 0 1 * 1",
                    "0 24 * * *",
                    "0 0 5-1 * *",
                    "every day at 13pm",
                    "every hour",
                    "not a cron",
                    "0 0 * * * extra",
                )
            ),
        ):
            with self.subTest(spec=spec):
                result = compare_calendar(spec)
                self.assertEqual(result["result"], "unknown")
                self.assertTrue(result["reason"])
                self.assertEqual(result["batches"], {})
