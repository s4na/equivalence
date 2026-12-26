"""Compare durable row effects across a forced interruption and two fresh workers."""

import json
import tempfile
import unittest
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path

from equivalence.batch_recovery import compare_recovery, once, run_recovery
from equivalence.cli import main
from equivalence.model import Unsupported

SPEC = {
    "batch": {"kind": "settle", "args": {"group": 2}},
    "table": "items",
    "keys": [2, 4, 7, 10],
    "set": {"done": 1},
    "stop_after": 2,
}


def target(*, pages=None, change=None, initial=0):
    rows = {f"[{k}]": {"id": k, "done": initial} for k in SPEC["keys"]}
    data = {"items": rows, "other": {}}
    slices = iter(pages or [[[2, 4]], [[7], [10]], []])
    identities = set()

    @contextmanager
    def launch():
        current = next(slices)

        def send(message):
            job = message["job"]
            identities.add(job["id"])
            assert len(identities) == 1
            assert job["args"] == SPEC["batch"]["args"]
            reply = {
                "token": message["token"],
                "id": job["id"],
                "status": "failed" if message.get("stop_after") == 2 else "completed",
                "result": {"pages": current},
                "jobs": [],
                "sql": [],
            }
            for page in current:
                for key in page:
                    rows[f"[{key}]"]["done"] = 1
                    reply["sql"].append(
                        {"sql": "UPDATE items SET done=1 WHERE id=?", "args": [key]}
                    )
            if change:
                change(data, reply)
            return reply

        yield send

    return launch, lambda: deepcopy(data)


class RecoveryTests(unittest.TestCase):
    def test_distinct_pages_with_identical_effects(self):
        report = compare_recovery(
            SPEC, target(), target(pages=[[[2], [4]], [[7, 10]], []])
        )
        self.assertEqual(report["result"], "match", report)
        self.assertEqual(report["left"]["runs"]["interrupt"]["ids"], [2, 4])
        self.assertEqual(report["right"]["runs"]["resume"]["ids"], [7, 10])

    def test_per_key_contract(self):
        self.assertTrue(once([2, "2"], ["2"], [2], []))
        self.assertFalse(once([2, "2"], [2], [2], []))
        self.assertFalse(once([2, 4], [2], [4, 4], []))
        self.assertFalse(once([2, 2], [2], [2], []))
        self.assertFalse(once([], [], [], []))
        self.assertFalse(once([2], [2], [], [2]))

    def test_shared_failures_never_match(self):
        for pages in (
            [[[2, 4]], [[7]], []],
            [[[2, 4]], [[4, 7, 10]], []],
            [[[2, 4]], [[7, 10, 10]], []],
            [[[2]], [[4, 7, 10]], []],
            [[[2, 4]], [[7, 10]], [[2]]],
        ):
            report = compare_recovery(SPEC, target(pages=pages), target(pages=pages))
            self.assertEqual(report["result"], "different", pages)

    def test_interruption_violation_survives_missing_replay(self):
        def lose_last_reply(_, reply):
            if not reply["result"]["pages"]:
                reply.pop("result")

        broken = target(pages=[[[2]], [[4, 7, 10]], []], change=lose_last_reply)
        report = compare_recovery(SPEC, broken, target())
        self.assertEqual(report["result"], "different")
        self.assertIn("interrupt: wrong interruption point", report["left"]["errors"])
        self.assertTrue(report["gaps"])

    def test_reported_pages_require_independently_observed_rows(self):
        def defect(data, reply):
            data["items"]["[7]"]["done"] = True

        report = compare_recovery(SPEC, target(change=defect), target(change=defect))
        self.assertIn("missing final values", report["left"]["errors"])
        self.assertEqual(report["result"], "different")

    def test_later_gaps_keep_known_differences_between_sides(self):
        def defect(_, reply):
            if reply["status"] == "failed":
                reply["result"]["notice"] = True
            else:
                reply.pop("result")

        report = compare_recovery(SPEC, target(change=defect), target())
        self.assertEqual(report["paths"], ["/interrupt/result/notice"])
        self.assertEqual(report["result"], "different")
        self.assertTrue(report["gaps"])

    def test_child_cannot_supply_the_root_commit(self):
        def target_with_child():
            state = {"items": {f"[{key}]": {"done": 0} for key in SPEC["keys"]}}
            steps = iter(([[2, 4]], [[7, 10]], []))

            @contextmanager
            def launch():
                pages = next(steps)

                def send(message):
                    child = message["job"]["kind"] == "write"
                    if child:
                        for key in pages[0]:
                            state["items"][f"[{key}]"]["done"] = 1
                    return {
                        "token": message["token"],
                        "id": message["job"]["id"],
                        "sql": [],
                        "result": {"pages": pages},
                        "status": "failed" if "stop_after" in message else "completed",
                        "jobs": []
                        if child or not pages
                        else [{"id": "w", "kind": "write", "args": []}],
                    }

                yield send

            return launch, lambda: deepcopy(state)

        report = compare_recovery(SPEC, target_with_child(), target_with_child())
        self.assertEqual(report["result"], "different")
        self.assertIn(
            "interrupt: child changed the root work table", report["left"]["errors"]
        )

    def test_detect_changes_outside_target_and_on_duplicate_delivery(self):
        def side_effect(data, reply):
            if not reply["result"]["pages"]:
                data["other"]["[1]"] = {"id": 1}

        report = compare_recovery(SPEC, target(), target(change=side_effect))
        self.assertTrue(report["paths"])
        self.assertIn(
            "replay: duplicate delivery changed state or published work",
            report["right"]["errors"],
        )

    def test_incomplete_evidence_and_failed_injection(self):
        for defect in (
            lambda _, r: r.update(status="completed"),
            lambda _, r: r.update(result={}),
            lambda _, r: r.update(result={"pages": [[True]]}),
            lambda _, r: r.update(attempts=2),
            lambda _, r: r.update(token="other"),
        ):
            report = compare_recovery(SPEC, target(change=defect), target())
            self.assertEqual(report["result"], "unknown", report)

    def test_mismatched_or_finished_fixtures_do_not_execute(self):
        def unexpected(*args):
            self.fail("driver must not start")

        for right in (0, 1):
            report = compare_recovery(
                SPEC,
                target(initial=1, change=unexpected),
                target(initial=right, change=unexpected),
            )
            self.assertEqual(report["result"], "unknown")

    def test_reject_invalid_plan_or_same_database_before_launch(self):
        for override in (
            {"keys": [1, 1, 1]},
            {"stop_after": 4},
            {"stop_after": False},
            {"set": {}},
        ):
            with self.assertRaises(Unsupported):
                compare_recovery({**SPEC, **override}, None, None)
        with self.assertRaises(Unsupported):
            run_recovery(SPEC, ["left", "mysql data"], ["right", "mysql   data"])

    def test_cli_calendar_output_feeds_the_recorder(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec = root / "spec.json"
            report = root / "calendar.json"
            cases = root / "batches.json"
            spec.write_text(
                json.dumps(
                    {
                        "start": "2024-02-28T00:00:00Z",
                        "end": "2024-03-02T00:00:00Z",
                        "kind": "recalculate",
                        "left": {"schedule": "0 0 * * *", "zone": "Asia/Tokyo"},
                        "right": {"schedule": "0 15 * * *", "zone": "UTC"},
                    }
                )
            )
            self.assertEqual(
                main(
                    [
                        "batch-calendar",
                        "--spec",
                        str(spec),
                        "--json",
                        str(report),
                        "--batches",
                        str(cases),
                    ]
                ),
                0,
            )
            self.assertEqual(
                json.loads(report.read_text())["batches"], json.loads(cases.read_text())
            )
            self.assertEqual(len(json.loads(cases.read_text())), 3)
