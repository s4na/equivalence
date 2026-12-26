"""Test serial outcomes independently of the concurrent worker protocol."""

import unittest
from copy import deepcopy

from equivalence.flows import compare_case
from equivalence.races import assess


def scenario():
    return {
        "jobs": [{"kind": "increment", "args": {"id": 1}} for _ in range(2)],
        "checkpoints": ["read"],
    }


def trial(*results, order=None, total=2):
    change = {"before": {"id": 1, "n": 0}, "after": {"id": 1, "n": total}}
    return {
        "initial": "a" * 64,
        "state": {"tallies": {"[1]": change}},
        "events": [
            {
                "status": "completed",
                "result": result,
                "attempts": 1,
                "checkpoints": ["read"],
                "mysql": {
                    "statements": [
                        "SELECT n FROM tallies WHERE id = 1",
                        "UPDATE tallies SET n = n + 1 WHERE id = 1",
                    ],
                    "effects": [{"kind": "update", "tables": ["tallies"]}],
                },
            }
            for result in results
        ],
        **({"order": list(order)} if order is not None else {}),
    }


def controls():
    # Each job reports the count before incrementing. Events use job indices.
    return [trial(*order, order=order) for order in ((0, 1), (1, 0), (0, 1), (1, 0))]


def capture(second):
    spec, serial, parallel = scenario(), controls(), [trial(0, 1), second]
    return {
        "profile": "mysql+races",
        "scenario": spec,
        "initial": serial[0]["initial"],
        "issues": {},
        "serial": serial,
        "parallel": parallel,
        **assess(spec, serial, parallel),
    }


class RaceVerdict(unittest.TestCase):
    def test_either_order_is_valid_including_a_successful_retry(self):
        reverse = trial(1, 0)
        reverse["events"][1]["attempts"] = 2
        self.assertEqual(capture(reverse)["result"], "consistent")
        self.assertEqual(
            compare_case(capture(trial(1, 0)), capture(trial(0, 1)))["result"], "match"
        )

    def test_state_and_all_job_results_must_match_one_order(self):
        failed = trial(0, 1)
        failed["events"][0]["status"] = "failed"
        for name, row in (
            ("lost update", trial(0, 1, total=1)),
            ("mixed orders", trial(0, 0)),
            ("changed result type", trial(False, 1)),
            ("concurrent failure", failed),
        ):
            with self.subTest(name=name):
                report = capture(row)
                self.assertEqual(report["result"], "conflict")
                self.assertEqual(len(report["conflicts"]), 1)
                conflict = report["conflicts"][0]
                self.assertEqual(conflict["trial"], 1)
                excluded = conflict["excluded"]
                self.assertEqual([e["order"] for e in excluded], [[0, 1], [1, 0]])
                self.assertTrue(all(e["paths"] for e in excluded))

    def test_partial_run_can_only_establish_a_conflict(self):
        safe = capture(trial(0, 1))
        row = capture(trial(0, 0))
        self.assertEqual(len(row["conflicts"]), 1)
        row["issues"]["races"] = "timeout"
        row["parallel"].pop(0)
        row["conflicts"][0]["trial"] = 0
        self.assertEqual(compare_case(safe, row)["result"], "different")
        with self.assertRaises(ValueError):
            assess(scenario(), controls(), [trial(0, 1)], partial=True)

    def test_three_jobs_need_all_six_orders(self):
        spec = scenario()
        spec["jobs"].append({"kind": "increment", "args": {"id": 1}})
        serial = [
            trial(*(order.index(i) for i in range(3)), order=order, total=3)
            for order in (
                (0, 1, 2),
                (0, 2, 1),
                (1, 0, 2),
                (1, 2, 0),
                (2, 0, 1),
                (2, 1, 0),
            )
        ]
        parallel = [trial(2, 1, 0, total=3), trial(1, 2, 0, total=3)]
        self.assertEqual(assess(spec, serial * 2, parallel)["result"], "consistent")
        with self.assertRaises(ValueError):
            assess(spec, serial[:-1] * 2, parallel)

    def test_controls_must_cover_stable_permutations(self):
        parallel = [trial(0, 1), trial(1, 0)]
        for change in (
            lambda s: s.pop(),
            lambda s: s[1].update(s[0]),
            lambda s: s[1].update(order=[1, 1]),
            lambda s: s[2]["events"][0].update(result=1),
            lambda s: s[3].update(initial="b" * 64),
        ):
            with self.subTest(line=change.__code__.co_firstlineno):
                serial = controls()
                change(serial)
                with self.assertRaises(ValueError):
                    assess(scenario(), serial, parallel)
        failed = controls()
        for control in failed:
            control["events"][0]["status"] = "failed"
        with self.assertRaises(ValueError):
            assess(scenario(), failed, parallel)
        malformed = controls()
        for control in malformed[1::2]:
            control["order"] = [True, False]
        with self.assertRaises(ValueError):
            assess(scenario(), malformed, parallel)

    def test_incomplete_trials_cannot_support_a_verdict(self):
        for change in (
            lambda p: p.pop(),
            lambda p: p[1].update(initial="b" * 64),
            lambda p: p[1].pop("state"),
            lambda p: p[1].update(state={"tallies": {}}),
            lambda p: p[1]["state"]["tallies"]["[1]"]["before"].update(n=9),
            lambda p: p[1]["events"].pop(),
            lambda p: p[1]["events"][1].pop("result"),
            lambda p: p[1]["events"][1].update(attempts=True),
            lambda p: p[1]["events"][1].update(attempts=0),
            lambda p: p[1]["events"][1].update(checkpoints=["write"]),
            lambda p: p[1]["events"][1]["mysql"].pop("statements"),
            lambda p: p[1]["events"][1]["mysql"].update(statements=[], effects=[]),
            lambda p: p[1]["events"][1]["mysql"].update(statements=["BROKEN"]),
            lambda p: p[1]["events"][1]["mysql"].update(effects=[]),
        ):
            with self.subTest(line=change.__code__.co_firstlineno):
                parallel = [trial(0, 1), trial(1, 0)]
                change(parallel)
                with self.assertRaises(ValueError):
                    assess(scenario(), controls(), parallel)

    def test_compare_recomputes_the_verdict_and_requires_same_inputs(self):
        safe = capture(trial(1, 0))
        conflict = capture(trial(0, 0))
        self.assertEqual(compare_case(safe, conflict)["result"], "different")
        self.assertEqual(compare_case(conflict, conflict)["result"], "unknown")
        self.assertEqual(
            compare_case(safe, safe, required=["http"])["result"], "unknown"
        )
        changed = deepcopy(safe)
        for item in [changed, *changed["serial"], *changed["parallel"]]:
            item["initial"] = "b" * 64
        self.assertEqual(compare_case(safe, changed)["result"], "unknown")
        altered = deepcopy(safe)
        altered["scenario"]["jobs"][0]["args"]["id"] = True
        self.assertEqual(compare_case(safe, altered)["result"], "unknown")
        for change in (
            lambda r: r.update(initial="b" * 64),
            lambda r: r["parallel"].pop(),
            lambda r: r["parallel"][1]["events"][0].update(result=0),
            lambda r: r.update(result="conflict"),
            lambda r: r.update(conflicts=[{}]),
        ):
            with self.subTest(line=change.__code__.co_firstlineno):
                row = deepcopy(safe)
                change(row)
                self.assertEqual(compare_case(row, row)["result"], "unknown")
