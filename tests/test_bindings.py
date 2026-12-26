"""Bind provenance explains conversions without introducing behavioral deltas."""

import unittest
from decimal import Decimal
from hashlib import sha256

from equivalence.flows import compare_case
from equivalence.recording import Sample, _Target, with_sources
from equivalence.services import service_capture

REQUEST = {"method": "GET", "path": "/items"}
HTTP = {"status": 200, "body": []}
READ = {"sql": "SELECT * FROM items WHERE id = ?", "args": [7]}


def snapshot():
    return {"items": {}}


def sample(*sql):
    return Sample(REQUEST, {"http": HTTP, "sql": list(sql)}, snapshot(), snapshot())


class Bindings(unittest.TestCase):
    def test_positions_and_types(self):
        statement = {
            "sql": "SELECT ?, ?, ?, ?, ?, ?",
            "args": [None, "", False, 0, True, Decimal("0.125")],
            "before": ["x", None, False, True, 1, 0.5],
        }
        row = sample({"sql": "SELECT 1", "args": []}, statement).record()
        self.assertEqual(
            row["bindings"]["request"],
            [
                {
                    "statement": 1,
                    "driver": [
                        "nil",
                        "s:" + sha256(b"").hexdigest(),
                        "b:false",
                        "n:0",
                        "b:true",
                        "d:0.125",
                    ],
                    "before": [
                        "s:" + sha256(b"x").hexdigest(),
                        "nil",
                        "b:false",
                        "b:true",
                        "n:1",
                        "d:0.5",
                    ],
                }
            ],
        )

    def test_partial_or_failed_evidence(self):
        for before in (None, [], [0, 1], ["\ud800"], [{}], [float("nan")]):
            row = sample({**READ, "before": before}).record()
            self.assertEqual(
                row["bindings"]["request"], [{"statement": 0, "driver": ["n:7"]}]
            )
        for bad in ({"error": True}, {"args": []}):
            self.assertNotIn("bindings", sample(READ, {**READ, **bad}).record())

    def test_projection_and_source_stability(self):
        def project(request, raw):
            raw.pop("sql")
            return {
                "request": request,
                "http": HTTP,
                "issues": {},
                "bindings": {"untrusted": True},
            }

        cast = sample({**READ, "before": ["7"]})
        driver = sample(READ)
        self.assertEqual(cast.record(project)["bindings"], cast.record()["bindings"])
        self.assertNotEqual(cast.record()["bindings"], driver.record()["bindings"])
        self.assertEqual(
            compare_case(cast.record(), driver.record())["result"], "match"
        )
        trial = sample(READ)
        trial.before = trial.after = {"items": {"[7]": {"id": 7}}}
        self.assertEqual(with_sources(cast, driver, [(trial, trial)])["issues"], {})

    def test_worker_indices_are_local_to_the_job_stream(self):
        def worker(message):
            return {
                "token": message["token"],
                "id": message["job"]["id"],
                "status": "completed",
                "jobs": [],
                "sql": [READ] if message["job"]["kind"] == "load" else [],
            }

        spec = {"kind": "load", "args": []}

        def dispatch(_):
            return {
                "http": HTTP,
                "sql": [READ],
                "jobs": [{"id": "a", "kind": "init", "args": []}, {"id": "b", **spec}],
            }

        with service_capture() as capture:
            case = (
                _Target(dispatch, snapshot, capture, worker, 2)
                .measure(REQUEST)
                .record()
            )
            batch = _Target(worker, snapshot, capture, None, 1).batch(spec)
        binds = [{"statement": 0, "driver": ["n:7"]}]
        self.assertEqual(case["bindings"], {"request": binds, "jobs": {"1": binds}})
        self.assertEqual(batch["bindings"], {"jobs": {"0": binds}})
        self.assertNotIn("bindings", batch["jobs"]["events"][0])
