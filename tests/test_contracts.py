"""Independent contracts can detect a defect on both sides of a migration."""

import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from equivalence.cli import main
from equivalence.contract_result import aggregate
from equivalence.flows import flows
from equivalence.model import Unsupported
from equivalence.sql import analyze

REQUEST = {"method": "POST", "path": "/items"}
REFUSED = {
    "request": REQUEST,
    "status": 422,
    "body": None,
    "state": {},
    "jobs": [],
    "no_writes": True,
}
JOB = {"kind": "notify", "args": {"ok": True}, "parent": None}
DELTA = {"items": {"[5]": {"before": None, "after": {"id": 5, "note": None}}}}


def request():
    return {
        "request": REQUEST,
        "profile": "mysql",
        "initial": "a" * 64,
        "http": {"status": 422, "body": None},
        "mysql": {"statements": []},
        "order": {"events": []},
        "state": {},
        "jobs": {"foreground": {}, "events": []},
    }


def check(capture, spec=REFUSED):
    pair = {"one": capture}
    report = flows(pair, pair, contracts={"one": spec})
    row = report["observations"][0]
    return row["contract"]["left"]


def job():
    return {
        **deepcopy(JOB),
        "status": "completed",
        "attempts": 1,
        "state": {},
        "mysql": analyze([]),
    }


class CaseContract(unittest.TestCase):
    def test_partial_evidence(self):
        for outcomes, result in (
            ([], "unknown"),
            (["match", "match"], "match"),
            (["unsupported"], "unknown"),
            (["match", "unknown"], "unknown"),
            (["unknown", "violation", "match"], "violation"),
        ):
            self.assertEqual(aggregate(outcomes), result)
        capture = request()
        self.assertEqual(check(capture)["result"], "match")
        del capture["jobs"]
        self.assertEqual(check(capture)["result"], "unknown")
        capture["http"]["status"] = 201
        outcome = check(capture)
        self.assertEqual(outcome["result"], "violation")
        self.assertEqual(outcome["checks"]["status"]["paths"], ["/status"])
        self.assertEqual(outcome["checks"]["jobs"]["result"], "unknown")
        self.assertEqual(outcome["checks"]["no_writes"]["result"], "unknown")

    def test_known_failure_and_gaps(self):
        capture = request()
        capture["http"]["status"] = 500
        capture["issues"] = {"http": "failed"}
        self.assertEqual(check(capture)["result"], "violation")
        self.assertEqual(check(capture, {"status": 500})["result"], "unknown")
        del capture["http"]["body"]
        self.assertEqual(check(capture)["result"], "violation")
        capture["request"] = {"missing": "path"}
        self.assertEqual(check(capture)["result"], "unknown")
        batch = request()
        del batch["http"], batch["request"]
        batch.update(
            profile="mysql+batch", batch={"kind": "notify", "args": JOB["args"]}
        )
        batch["jobs"]["events"] = [job()]
        self.assertEqual(check(batch, {"no_writes": True})["result"], "match")
        batch["issues"] = {"mysql": "partial"}
        self.assertEqual(check(batch, {"no_writes": True})["result"], "unknown")

    def test_exact_typed_changes(self):
        capture = request()
        del capture["jobs"]
        capture["state"] = deepcopy(DELTA)
        spec = {"state": DELTA}
        self.assertEqual(check(capture, spec)["result"], "match")
        row = capture["state"]["items"]["[5]"]["after"]
        del row["note"]
        row["id"] = "5"
        self.assertEqual(
            check(capture, spec)["checks"]["state"]["paths"],
            [
                "/state/items/[5]/after/id",
                "/state/items/[5]/after/note",
            ],
        )
        capture["state"] = {"bad": {}}
        self.assertEqual(check(capture, spec)["result"], "unknown")
        capture = request()
        capture["http"]["body"] = {"ok": 1, "a/b": 0}
        expected = {"body": {"ok": True, "a/b": False}}
        self.assertEqual(
            check(capture, expected)["checks"]["body"]["paths"],
            ["/body/a~1b", "/body/ok"],
        )

    def test_headers_must_match_the_entire_recorded_selection(self):
        capture = request()
        spec = {"headers": {"Content-Type": "text/plain", "Vary": ["A", "B"]}}
        self.assertEqual(check(capture, spec)["result"], "unknown")
        headers = {"content-type": ["text/plain"], "vary": ["A", "B"]}
        capture["http"]["headers"] = headers
        self.assertEqual(check(capture, spec)["result"], "match")
        headers["vary"].reverse()
        del headers["content-type"]
        headers["X-Extra"] = "secret"
        result = check(capture, spec)
        self.assertEqual(result["result"], "violation")
        self.assertEqual(
            result["checks"]["headers"]["paths"],
            [
                "/headers/content-type",
                "/headers/vary/0",
                "/headers/vary/1",
                "/headers/x-extra",
            ],
        )
        self.assertNotIn("secret", json.dumps(result))
        for invalid in (None, {"X": [], "Y": 1}, {"A": "1", "a": "1"}):
            capture["http"]["headers"] = invalid
            self.assertEqual(check(capture, spec)["result"], "unknown")
            with self.assertRaises(Unsupported):
                check(capture, {"headers": invalid})
        capture["http"]["headers"] = {}
        self.assertEqual(check(capture, {"headers": {}})["result"], "match")
        capture["issues"] = {"http": "partial"}
        self.assertEqual(check(capture, {"headers": {}})["result"], "unknown")

    def test_job_contract(self):
        capture = request()
        work = job()
        capture["jobs"]["events"] = [work]
        self.assertEqual(check(capture)["result"], "violation")
        spec = {"jobs": [JOB]}
        self.assertEqual(check(capture, spec)["result"], "match")
        work["args"]["ok"] = 1
        self.assertEqual(
            check(capture, spec)["checks"]["jobs"]["paths"], ["/jobs/0/args/ok"]
        )
        work["args"]["ok"] = True
        work["status"] = "failed"
        self.assertEqual(check(capture, spec)["result"], "violation")
        work["status"] = "completed"
        work["attempts"] = 2
        self.assertEqual(check(capture, {"no_writes": True})["result"], "unknown")

    def test_a_rollback_is_still_a_write(self):
        sql = analyze(
            [
                {"sql": statement, "args": []}
                for statement in ("BEGIN", "DELETE FROM items", "ROLLBACK")
            ]
        )
        capture = request()
        capture["mysql"]["statements"] = sql["statements"]
        capture["order"]["events"] = sql["effects"]
        self.assertEqual(check(capture)["checks"]["no_writes"]["result"], "violation")
        del capture["jobs"]
        self.assertEqual(check(capture)["result"], "violation")
        capture["order"]["events"] = []
        self.assertEqual(check(capture)["result"], "unknown")
        capture = request()
        capture["jobs"]["events"] = [{**job(), "mysql": sql}]
        self.assertEqual(check(capture, {"no_writes": True})["result"], "violation")

    def test_missing_peer_does_not_hide_a_known_contract_violation(self):
        capture = request()
        capture["http"]["status"] = 409
        report = flows({"one": capture}, {}, contracts={"one": {"status": 422}})
        row = report["observations"][0]
        self.assertEqual(row["result"], "unknown")
        self.assertEqual(row["contract"]["left"]["result"], "violation")
        self.assertEqual(row["contract"]["right"]["result"], "unknown")
        self.assertEqual(report["contract_counts"], {"violation": 1})

    def test_coverage_and_unsupported(self):
        report = flows({"a": request()}, {"a": request()}, contracts={"b": REFUSED})
        self.assertEqual(report["contract_counts"], {"unknown": 2})
        report = flows({}, {}, contracts={"x": REFUSED})
        self.assertEqual(report["contract_counts"], {"unknown": 1})
        for spec in [
            {},
            {"typo": True},
            {"status": True},
            {"state": {"table": []}},
            {"jobs": [{**JOB, "parent": 0}]},
            {"no_writes": False},
            {"no_writes": True, "publish_after_commit": "job"},
            {"batch": {"kind": "example", "args": []}, "body": {}},
            {"batch": {"kind": "example", "args": []}, "headers": {}},
        ]:
            with self.subTest(spec=spec), self.assertRaises(Unsupported):
                check(request(), spec)
        self.assertEqual(
            check({**request(), "projection": "adapter"})["result"], "unknown"
        )

    def test_cli_retains_pair_result(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cases, rules = root / "cases.json", root / "rules.json"
            rules.write_text(json.dumps({"deny": REFUSED}))
            for code, result in [(0, "match"), (1, "violation"), (2, "unknown")]:
                capture = request()
                if code == 1:
                    capture["jobs"]["events"].append(job())
                elif code == 2:
                    del capture["jobs"]
                cases.write_text(json.dumps({"deny": capture}))
                output = root / f"report{code}.json"
                html = output.with_suffix(".html")
                args = [
                    "flows",
                    "--left",
                    cases,
                    "--right",
                    cases,
                    "--contracts",
                    rules,
                    "--json",
                    output,
                    "--html",
                    html,
                ]
                self.assertEqual(main(list(map(str, args))), code)
                report = json.loads(output.read_text())
                self.assertEqual(report["counts"], {"match": 1})
                self.assertEqual(report["contract_counts"], {result: 1})
                self.assertIn("Case contract", html.read_text())
