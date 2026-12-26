"""Use actual disposable children to test abrupt batch interruption."""

import json
import os
import sys
import unittest
from contextlib import contextmanager
from copy import deepcopy

from equivalence.batch_crash import interrupt, valid_cut
from equivalence.batch_recovery import compare_recovery
from equivalence.model import Unsupported

PLAN = {
    "batch": {"kind": "finish", "args": {}},
    "table": "items",
    "keys": [1, 2, 3],
    "set": {"done": 1},
    "stop_after": 1,
    "crash": True,
}

WORKER = """
import json, os, sys
msg = json.loads(input())
assert msg["crash"] and msg["stop_after"] == 1
reply = {"token": msg["token"], "id": msg["job"]["id"], "pid": os.getpid(),
         "checkpoint": "before_commit", "pages": [[1]], "pending": 2}
reply.update(json.loads(sys.argv[1]))
print(json.dumps(reply), flush=True)
input()
"""


def actor(*, update=None, skip=False, steps=None):
    rows = {f"[{i}]": {"id": i, "done": 0} for i in PLAN["keys"]}
    state = {"items": rows}
    ids = set()

    def snapshot():
        return deepcopy(state)

    def crash(job, _count):
        ids.add(job["id"])
        rows["[1]"]["done"] = 1
        live = snapshot()
        dirty = snapshot()
        dirty["items"]["[2]"]["done"] = 1
        point = {"pages": [[1]], "pending": 2}
        if update:
            update(point, live, dirty, state)
        return point, live, dirty, snapshot()

    steps = iter(steps or ([[2, 3]], []))

    @contextmanager
    def launch():
        pages = next(steps)

        def send(message):
            assert "crash" not in message and "stop_after" not in message
            assert ids == {message["job"]["id"]}
            if skip or pages is None:
                raise ValueError("no worker reply")
            for page in pages:
                for key in page:
                    rows[f"[{key}]"]["done"] = 1
            return {
                "id": message["job"]["id"],
                "token": message["token"],
                "status": "completed",
                "result": {"pages": pages},
                "jobs": [],
                "sql": [],
            }

        yield send

    return launch, snapshot, crash


class CrashTests(unittest.TestCase):
    def test_valid_cut(self):
        self.assertTrue(valid_cut([2, "2", 4], 2, ["2", 2], 4, [2, "2"], ["2", 2]))
        for args in (
            ([1], 0, [], 1, [], []),
            ([1, 1], 1, [1], 2, [1], [1]),
            ([1, 1, 2], 1, [1], 2, [1], [1]),
            ([1, 2, 3], 2, [1], 2, [1], [1]),
            ([1, 2, 3], 2, [1, 1], 2, [1, 1], [1, 1]),
            ([1, 2], 1, [3], 2, [3], [3]),
            ([1, 2], 1, [1], 3, [1], [1]),
            ([1, 2], 1, [1], 1, [1], [1]),
            ([1, 2], 1, [1], 2, [], [1]),
            ([1, 2], 1, [1], 2, [1], []),
        ):
            self.assertFalse(valid_cut(*args), args)

    def test_kill_the_waiting_child_and_read_both_isolations(self):
        def reader(*, read_uncommitted=False):
            return read_uncommitted

        reply, live, dirty, after = interrupt(
            [sys.executable, "-c", WORKER, "{}"],
            os.environ,
            {"id": "my-job"},
            1,
            reader,
        )
        self.assertEqual(reply["id"], "my-job")
        self.assertEqual((live, dirty, after), (False, True, False))

    def test_unbound_or_malformed_checkpoint_never_counts(self):
        for defect in (
            {"token": "other"},
            {"id": "other"},
            {"pid": -1},
            {"checkpoint": "after_commit"},
            {"jobs": []},
        ):
            with self.subTest(defect=defect), self.assertRaises(ValueError):
                interrupt(
                    [sys.executable, "-c", WORKER, json.dumps(defect)],
                    os.environ,
                    {"id": "my-job"},
                    1,
                    lambda **_: {},
                )

    def test_missing_checkpoint_times_out(self):
        with self.assertRaisesRegex(ValueError, "timed out"):
            interrupt(
                [sys.executable, "-c", "input(); input()"],
                os.environ,
                {"id": "job"},
                1,
                dict,
                timeout=0.2,
            )

    def test_crash_recovery_uses_only_durable_rows(self):
        report = compare_recovery(PLAN, actor(), actor())
        self.assertEqual(report["result"], "match", report)
        self.assertEqual(report["left"]["runs"]["interrupt"]["ids"], [1])
        self.assertEqual(report["left"]["runs"]["resume"]["ids"], [2, 3])
        with self.assertRaises(Unsupported):
            compare_recovery({**PLAN, "crash": 1}, None, None)

    def test_missing_pending_update_never_proves_rollback(self):
        for change in (
            lambda _p, live, dirty, _s: dirty.update(live),
            lambda _p, _l, dirty, _s: dirty["items"]["[2]"].update(done=2),
        ):
            report = compare_recovery(PLAN, actor(update=change), actor())
            self.assertEqual(report["result"], "unknown", report)
            self.assertEqual(report["left"]["runs"], {})

    def test_bad_prefix_survives_later_gaps(self):
        for change in (
            lambda p, *_: p.update(pending=1),
            lambda p, *_: p.update(pages=[[3]]),
            lambda _p, _l, _d, s: s["items"]["[1]"].update(done=2),
        ):
            report = compare_recovery(PLAN, actor(update=change, skip=True), actor())
            self.assertEqual(report["result"], "different", report)
            self.assertTrue(report["gaps"])

    def test_lost_replay_preserves_violations_in_completed_work(self):
        for pages, result in (
            ([[2, 3]], "unknown"),
            ([[2, 2, 3]], "different"),
            ([[2]], "different"),
        ):
            steps = (pages, None)
            report = compare_recovery(PLAN, actor(steps=steps), actor(steps=steps))
            self.assertEqual(report["result"], result, report)
            self.assertTrue(report["gaps"])
            self.assertEqual(bool(report["left"]["errors"]), result == "different")
