"""Check the checkpoint protocol and fixture lifecycle without timing assumptions."""

import json
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from equivalence.cli import main
from equivalence.flows import compare_case, flows
from equivalence.model import Unsupported
from equivalence.parallel import execute, run_cases
from equivalence.recording import driver

CASE = {
    "jobs": [{"kind": "add", "args": [n]} for n in (1, 2)],
    "checkpoints": ["read", "commit"],
}


class DriverTest(unittest.TestCase):
    def setUp(self):
        self.total = -1
        self.resets = 0

    def reset(self):
        self.total = 0
        self.resets += 1

    def snapshot(self):
        return {"counters": {"[1]": {"id": 1, "total": self.total}}}

    def run_case(self, alter=lambda row: None, reset=None):
        @contextmanager
        def launch():
            def handle():
                start = yield
                job = start["job"]
                delta = job["args"][0]
                stale = self.total + delta
                token = start["token"]
                for stop in CASE["checkpoints"]:
                    next_step = yield {
                        "checkpoint": stop,
                        "id": job["id"],
                        "token": token,
                    }
                    self.assertEqual(next_step["resume"], stop)
                    self.assertEqual(next_step["id"], job["id"])
                    self.assertNotEqual(next_step["token"], token)
                    token = next_step["token"]
                self.total = stale
                yield {
                    "token": token,
                    "id": job["id"],
                    "status": "completed",
                    "jobs": [],
                    "sql": [
                        {
                            "sql": "UPDATE counters SET total = ? WHERE id = 1",
                            "args": [stale],
                        }
                    ],
                    "result": delta,
                }

            coroutine = handle()
            next(coroutine)

            def send(message):
                value = coroutine.send(message)
                alter(value)
                return value

            yield send

        return execute(CASE, self.snapshot, reset or self.reset, launch)

    def test_serial_identity_and_parallel_lost_update(self):
        row = self.run_case()
        self.assertEqual(row["result"], "conflict")
        self.assertEqual(self.resets, 7)
        self.assertEqual(self.total, 0)
        self.assertEqual(len(row["conflicts"]), 2)
        for trial in row["serial"]:
            self.assertEqual([event["result"] for event in trial["events"]], [1, 2])
            self.assertEqual(trial["state"]["counters"]["[1]"]["after"]["total"], 3)
        for trial in row["parallel"]:
            self.assertIn(trial["state"]["counters"]["[1]"]["after"]["total"], (1, 2))

    def test_protocol_gaps_are_not_evidence_of_contention(self):
        for edit in (
            lambda r: r.update(token="wrong"),
            lambda r: r.update(checkpoint="late") if "checkpoint" in r else None,
            lambda r: r.update(id="wrong") if "result" in r else None,
            lambda r: r.update(token="early") if "result" in r else None,
            lambda r: r.update(jobs=[{}]) if "result" in r else None,
            lambda r: r.update(issues={"mysql": "gap"}) if "result" in r else None,
            lambda r: r.update(redis={}) if "result" in r else None,
            lambda r: r.pop("result", None),
            lambda r: r.update(sql=None) if "result" in r else None,
        ):
            with self.subTest(line=edit.__code__.co_firstlineno):
                row = self.run_case(edit)
                self.assertEqual(row["result"], "unknown")
                self.assertIn("races", row["issues"])
                self.assertEqual(compare_case(row, row)["result"], "unknown")
                self.assertEqual(self.total, 0)

    def test_reset_drift_stops_before_another_job_starts(self):
        def drift():
            finished = self.total == 3
            self.reset()
            if self.resets == 2 and finished:
                self.total = 12

        dispatches = []
        row = self.run_case(lambda _: dispatches.append(self.resets), reset=drift)
        self.assertEqual(row["result"], "unknown")
        self.assertEqual(set(dispatches), {1})
        self.assertEqual(len(row["serial"]), 1)
        self.assertEqual(self.resets, 3)

    def test_observed_loss_survives_a_later_timeout(self):
        def stop_late(_reply):
            if self.resets == 6:
                raise TimeoutError

        row = self.run_case(stop_late)
        self.assertIn("races", row["issues"])
        self.assertEqual(row["result"], "conflict")
        self.assertEqual(len(row["conflicts"]), 1)
        self.assertEqual(self.total, 0)

    def test_timeout_includes_blocked_input_pipe(self):
        command = [sys.executable, "-c", "import time; time.sleep(3)"]
        with self.assertRaises(TimeoutError), driver(command, timeout=0.2) as send:
            send({"data": "x" * 2_000_000})

    def test_manifest_rejected_before_reset_or_database_access(self):
        with patch("equivalence.parallel.mysql_reader") as reader:
            for change in (
                {"checkpoints": []},
                {"checkpoints": ["x", "x"]},
                {"jobs": CASE["jobs"] * 2},
                {"jobs": CASE["jobs"][:1]},
                {"jobs": [{}, {}]},
                {"trials": True},
                {"trials": 21},
                {"reset": "command"},
            ):
                with self.assertRaises(Unsupported):
                    run_cases({"a": CASE, "b": CASE | change}, "app", "db", "reset")
            reader.assert_not_called()

    def test_cli_unknown_and_escaped_html(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        data, output, html = (
            root / name for name in ("cases.json", "result.json", "flow.html")
        )
        data.write_text(json.dumps({"<sample>": CASE}))
        record = self.run_case(lambda r: r.update(token="mismatch"))
        with patch(
            "equivalence.cli_capture.run_cases", return_value={"<sample>": record}
        ):
            self.assertEqual(
                main(
                    [
                        "races",
                        "--cases",
                        str(data),
                        "--driver",
                        "test",
                        "--database",
                        "db",
                        "--reset",
                        "reset",
                        "--out",
                        str(output),
                    ]
                ),
                2,
            )
        self.assertEqual(
            main(
                [
                    "flows",
                    "--left",
                    str(output),
                    "--right",
                    str(output),
                    "--html",
                    str(html),
                ]
            ),
            2,
        )
        self.assertIn("&lt;sample&gt;", html.read_text())
        self.assertNotIn("<sample>", html.read_text())

    def test_baseline_with_an_absent_case_on_one_side(self):
        base = {"request": {"method": "GET", "path": "/totals"}}
        report = flows(
            {"base": base}, {"base": base, "other": self.run_case()}, baseline="base"
        )
        missing = report["observations"][1]
        self.assertEqual(missing["result"], "unknown")
        self.assertIn("reason", missing["variation"]["left"])
