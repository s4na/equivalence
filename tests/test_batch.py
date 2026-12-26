"""Standalone jobs share the same recorder and evidence contract as queued work."""

import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from equivalence.cli import main
from equivalence.flows import compare_case, flows
from equivalence.model import Unsupported
from equivalence.recording import _Target, record_cases
from equivalence.services import _Capture, service_capture

SPEC = {"kind": "recalculate", "args": {"bucket": 3}}
CHILD = {"id": "local", "kind": "check", "args": [3]}


def state(value):
    return {"meters": {"[3]": {"id": 3, "total": value}}}


def reply(message, **values):
    return {
        "token": message["token"],
        "id": message["job"]["id"],
        "sql": [],
        "status": "completed",
        "jobs": [],
        **values,
    }


def run_batch(*, spec=SPEC, limit=2, total=9, child=None, root=None):
    states = iter([state(1), state(9), state(total)])

    def start(msg):
        if msg["job"]["kind"] == CHILD["kind"]:
            return reply(msg)
        return reply(
            msg,
            jobs=[CHILD],
            sql=[{"sql": "UPDATE meters SET total=? WHERE id=?", "args": [9, 3]}],
        )

    with service_capture() as capture:
        return _Target(
            root or start, lambda: next(states), capture, child or reply, limit
        ).batch(spec)


class BatchTest(unittest.TestCase):
    def test_independent_roots_and_child_workers(self):
        calls = []

        def root(msg):
            calls.append(("driver", msg["job"]["kind"]))
            return reply(
                msg, jobs=[CHILD] if msg["job"]["kind"] == SPEC["kind"] else []
            )

        def worker(msg):
            calls.append(("worker", msg["job"]["kind"]))
            return reply(msg, result=0, attempts=2)

        first = run_batch(root=root, child=worker)
        self.assertEqual(calls, [("driver", "recalculate"), ("worker", "check")])
        self.assertNotIn("http", first)
        self.assertNotIn("request", first)
        self.assertEqual(first["batch"], SPEC)
        self.assertEqual(first["jobs"]["foreground"], {})
        events = first["jobs"]["events"]
        self.assertEqual([e["parent"] for e in events], [None, 0])
        self.assertEqual(events[1]["attempts"], 2)
        self.assertEqual(events[1]["result"], 0)
        self.assertEqual(first["state"], events[0]["state"])
        self.assertEqual(first["state"]["meters"]["[3]"]["after"]["total"], 9)
        self.assertEqual(
            compare_case(first, run_batch(root=root, child=worker))["result"], "match"
        )
        self.assertEqual(
            compare_case(first, first, required=["http"])["result"], "unknown"
        )

    def test_temporal_state_and_retries_matter_even_if_final_rows_agree(self):
        first = run_batch(total=1)
        second = run_batch(total=1, child=lambda msg: reply(msg, attempts=3))
        self.assertEqual(first["state"], {})
        self.assertEqual(len(first["mysql"]["statements"]), 1)
        self.assertEqual(first["order"]["events"][0]["job"], 0)
        self.assertEqual(
            first["jobs"]["events"][1]["state"]["meters"]["[3]"]["before"]["total"], 9
        )
        row = compare_case(first, second)
        self.assertEqual(row["layers"]["jobs"]["paths"], ["/events/1/attempts"])
        self.assertEqual(row["result"], "different")
        self.assertEqual(row["impact"], "behavior")

    def test_invalid_evidence_never_matches_itself(self):
        for change in (
            lambda r: r.update(http={"status": 200, "body": {}}),
            lambda r: r["batch"]["args"].update(bucket=True),
            lambda r: r["jobs"]["events"][0].update(kind="unrelated"),
            lambda r: r["jobs"]["events"][1].update(parent=None),
            lambda r: r["jobs"]["events"][1].update(issues={"mysql": "incomplete"}),
            lambda r: r["jobs"]["events"][1].update(
                projection="adapter", mysql={"effects": []}
            ),
            lambda r: r["jobs"]["events"].clear(),
            lambda r: r["jobs"].update(foreground={"extra": {}}),
            lambda r: r["mysql"]["statements"].clear(),
            lambda r: r["order"].update(events=[]),
            lambda r: r.pop("state"),
            lambda r: r["jobs"]["events"][1].update(state={"bad": None}),
            lambda r: r["state"].clear(),
        ):
            with self.subTest(line=change.__code__.co_firstlineno):
                row = deepcopy(run_batch())
                change(row)
                self.assertEqual(compare_case(row, row)["result"], "unknown")

    def test_parents_follow_breadth_first_execution(self):
        row = run_batch()
        events = row["jobs"]["events"]
        events.extend([deepcopy(events[1]), deepcopy(events[1])])
        events[3]["parent"] = 1
        self.assertEqual(compare_case(row, row)["result"], "match")
        events[2], events[3] = events[3], events[2]
        self.assertEqual(compare_case(row, row)["result"], "unknown")

    def test_batch_service_calls_and_timeline_span_job_boundaries(self):
        capture = _Capture(timeline=True)
        capture.layers = ["redis", "search"]

        def driver(msg):
            if msg["job"]["kind"] == SPEC["kind"]:
                with capture.observe("redis") as call:
                    call.update(command="GET", args=["total"])
                return reply(msg, jobs=[CHILD])
            with capture.observe("mysql") as call:
                call.update(index=0)
            with capture.observe("search") as call:
                call.update(path="/meters/_count")
            return reply(msg, sql=[{"sql": "SELECT id FROM meters", "args": []}])

        first = _Target(driver, lambda: state(1), capture, None, 2).batch(SPEC)
        self.assertEqual(first["timeline"]["events"], ["redis", "mysql", "search"])
        required = ["redis", "search", "timeline"]
        self.assertEqual(
            compare_case(first, first, required=required)["result"], "match"
        )
        for index, layer in enumerate(("redis", "search")):
            broken = deepcopy(first)
            broken[layer]["calls"][0] = None
            broken["jobs"]["events"][index][layer]["calls"][0] = None
            broken.pop("timeline")
            for event in broken["jobs"]["events"]:
                event.pop("timeline")
            self.assertEqual(
                compare_case(broken, broken, required=[layer])["result"], "unknown"
            )
        raw = run_batch(root=lambda m: reply(m, redis={"calls": [{"command": "GET"}]}))
        self.assertIn("jobs", raw["issues"])
        self.assertEqual(compare_case(raw, raw)["result"], "unknown")

    def test_invalid_execution_and_failed_jobs_cannot_match(self):
        good = run_batch()
        for row in (
            run_batch(limit=1),
            run_batch(child=lambda msg: reply(msg, token="unrelated")),
            run_batch(child=lambda msg: reply(msg, jobs=[CHILD]), limit=4),
            run_batch(child=lambda msg: reply(msg, sql=None)),
        ):
            self.assertIn("jobs", row["issues"])
            self.assertEqual(compare_case(row, row)["result"], "unknown")
        failed = run_batch(child=lambda msg: reply(msg, status="failed"))
        self.assertEqual(compare_case(failed, failed)["result"], "unknown")
        self.assertEqual(compare_case(good, failed)["result"], "different")

    def test_batch_inputs_and_initial_state_must_match_across_sides(self):
        first = run_batch()
        second = run_batch(spec={"kind": "recalculate", "args": {"bucket": "3"}})
        self.assertEqual(compare_case(first, second)["result"], "unknown")
        pair = {"initial": first, "changed": second}
        report = flows(pair, pair, baseline="initial")
        changed = report["observations"][0]["variation"]
        self.assertIn("/batch/args/bucket", changed["left"]["paths"])
        self.assertIn("/jobs/events/0/args/bucket", changed["right"]["paths"])
        self.assertEqual(
            compare_case(first, first | {"initial": "a" * 64})["result"], "unknown"
        )
        self.assertEqual(compare_case(first, {"request": SPEC})["result"], "unknown")

    def test_cli_compares_jobs_and_renders_escaped_details(self):
        row = run_batch(spec={"kind": "<preview>", "args": []})
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        data, html = root / "run.json", root / "run.html"
        data.write_text(json.dumps({"weekly": row}))
        self.assertEqual(
            main(
                [
                    "flows",
                    "--left",
                    str(data),
                    "--right",
                    str(data),
                    "--html",
                    str(html),
                ]
            ),
            0,
        )
        self.assertIn("&lt;preview&gt;", html.read_text())
        self.assertNotIn("<preview>", html.read_text())

    def test_bad_manifest_and_http_trials_fail_before_starting_a_process(self):
        with patch("equivalence.recording.mysql_reader") as reader:
            for bad in (
                {"kind": "", "args": {}},
                SPEC | {"id": "local"},
                {"kind": "x"},
                SPEC | {"args": 1},
            ):
                with self.assertRaises(Unsupported):
                    record_cases(
                        {"ok": SPEC, "bad": bad}, "driver", "db", standalone=True
                    )
            with self.assertRaises(Unsupported):
                record_cases(
                    {"x": SPEC}, "driver", "db", [("clone", "db")], standalone=True
                )
            reader.assert_not_called()
