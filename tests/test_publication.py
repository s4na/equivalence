"""Separate pairwise agreement from a common publication contract."""

import json
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from equivalence.checkpoints import markers
from equivalence.cli import main
from equivalence.flows import compare_case, flows
from equivalence.publication import verdict
from equivalence.recording import Sample
from equivalence.sql import analyze

COMMITTED = ["begin", "write", "commit", "publish"]


def capture(position=3):
    mysql = analyze(
        [
            {"sql": sql, "args": []}
            for sql in ["BEGIN", "UPDATE counters SET total = 2 WHERE id = 1", "COMMIT"]
        ]
    )
    delta = {"counters": {"[1]": {"before": {"total": 1}, "after": {"total": 2}}}}
    child = {
        "parent": None,
        "kind": "notify",
        "args": {},
        "status": "completed",
        "attempts": 1,
        "mysql": analyze([]),
        "state": {},
        "enqueues": [],
    }
    return {
        "profile": "mysql",
        "initial": "a" * 64,
        "request": {"method": "PUT", "path": "/test"},
        "http": {"status": 200, "body": {}},
        "mysql": {"statements": mysql["statements"]},
        "order": {"events": mysql["effects"]},
        "state": delta,
        "jobs": {
            "foreground": deepcopy(delta),
            "events": [child],
            "enqueues": [position],
        },
    }


def check(capture, target="@request"):
    pair = {"case": capture}
    row = flows(pair, pair, publish_after_commit=target)["observations"][0]
    return row["publication"]["left"]["result"]


class Publication(unittest.TestCase):
    def test_contract(self):
        for steps in (COMMITTED, ["begin", "write", "write", "commit", "publish"]):
            self.assertEqual(verdict(steps, True), "match")
        for steps in (
            [],
            ["write", "commit", "publish"],
            ["begin", "commit", "publish"],
            ["begin", "write", "publish", "commit"],
            ["write", "write", "commit", "publish"],
            ["begin", "rollback", "commit", "publish"],
            COMMITTED[:-1],
            COMMITTED + ["publish"],
            COMMITTED + COMMITTED,
        ):
            self.assertEqual(verdict(steps, True), "violation")
        self.assertEqual(verdict(COMMITTED, False), "violation")
        for steps in (None, tuple(COMMITTED), ["other"], [False], [{}]):
            self.assertEqual(verdict(steps, True), "unknown")
        for durable in (None, 1):
            self.assertEqual(verdict(COMMITTED, durable), "unknown")

    def test_alignment(self):
        reply = {
            "sql": [{}, {}],
            "jobs": [{"id": "a"}, {"id": "b"}],
            "enqueues": [{"id": "a", "after": 1}, {"id": "b", "after": 2}],
        }
        self.assertEqual(markers(reply), {"enqueues": [1, 2]})
        self.assertEqual(markers({}), {})
        for invalid in (None, [], reply["enqueues"][::-1]):
            with self.assertRaises(ValueError):
                markers({**reply, "enqueues": invalid})
        for key, value in (("id", "a"), ("after", True), ("after", 3), ("after", 0)):
            broken = deepcopy(reply)
            broken["enqueues"][1][key] = value
            with self.assertRaises(ValueError):
                markers(broken)

    def test_pending_publications_without_worker(self):
        raw = {"sql": [], "http": {"status": 200, "body": {}}}
        for positions in ([], None, [{"id": "a", "after": 0}]):
            record = Sample(
                {"path": "/"},
                {**raw, "enqueues": positions},
                {"rows": {}},
                {"rows": {}},
            ).record()
            expected = "match" if positions == [] else "unknown"
            self.assertEqual(compare_case(record, record)["result"], expected)

    def test_evidence(self):
        self.assertEqual(check(capture()), "match")
        self.assertEqual(check(capture(2)), "violation")
        self.assertEqual(check(capture(), "missing"), "unknown")
        self.assertEqual(check(capture(), "notify"), "violation")
        row = capture()
        self.assertEqual(compare_case(row, capture(2))["impact"], "behavior")
        del row["jobs"]["enqueues"]
        self.assertEqual(check(row), "unknown")
        self.assertEqual(compare_case(row, capture())["result"], "unknown")
        for invalid in ([], None, [True], [4], [-1], [3, 3]):
            row["jobs"]["enqueues"] = invalid
            self.assertEqual(check(row), "unknown")
        row = capture()
        row["jobs"]["events"][0]["attempts"] = 2
        self.assertEqual(check(row), "unknown")
        row = capture()
        row["order"]["events"][-1] = {"kind": "rollback"}
        self.assertEqual(check(row), "unknown")
        row = capture()
        row["state"] = {}
        self.assertEqual(check(row), "unknown")
        row["jobs"]["foreground"] = {}
        self.assertEqual(check(row), "violation")
        row = capture()
        for changes in [row["state"], row["jobs"]["foreground"]]:
            changes["other"] = changes.pop("counters")
        self.assertEqual(check(row), "unknown")

    def test_contract_does_not_require_a_comparable_peer(self):
        broken = {**capture(), "request": {"unrelated": 0}}
        self.assertEqual(check(broken), "unknown")
        pair = {"x": broken}
        row = flows(pair, pair, contracts={"x": {"publish_after_commit": "@request"}})[
            "observations"
        ][0]
        self.assertEqual(row["contract"]["result"], "unknown")
        other = {**capture(), "initial": "b" * 64}
        for peer, result in [({}, "unknown"), ({"x": other}, "match")]:
            report = flows({"x": capture(2)}, peer, publish_after_commit="@request")
            (row,) = report["observations"]
            self.assertEqual(row["result"], "unknown")
            self.assertEqual(row["publication"]["left"]["result"], "violation")
            self.assertEqual(row["publication"]["right"]["result"], result)
        for key in ("http", "initial", "mysql", "order", "request", "state"):
            self.assertEqual(
                check({k: v for k, v in capture().items() if k != key}), "unknown"
            )
        invalid = capture()
        invalid["jobs"]["events"][0].update(projection="adapter", mysql={"effects": []})
        self.assertEqual(check(invalid), "unknown")

    def test_cli_checks_shared_failures_independently(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "pair.json"
            row = capture(2)
            args = [
                "flows",
                "--left",
                path,
                "--right",
                path,
                "--publish-after-commit",
                "@request",
            ]
            for code, positions, expected in [
                (1, [2], "violation"),
                (0, [3], "match"),
                (2, None, "unknown"),
            ]:
                if positions is None:
                    del row["jobs"]["enqueues"]
                else:
                    row["jobs"]["enqueues"] = positions
                path.write_text(json.dumps({"case": row}))
                report = Path(folder) / f"report{code}.json"
                html = report.with_suffix(".html")
                self.assertEqual(
                    main([str(x) for x in [*args, "--json", report, "--html", html]]),
                    code,
                )
                observation = json.loads(report.read_text())["observations"][0]
                self.assertEqual(observation["result"], "match")
                for side in ("left", "right"):
                    self.assertEqual(
                        observation["publication"][side]["result"], expected
                    )
                self.assertIn("Publication contract", html.read_text())
