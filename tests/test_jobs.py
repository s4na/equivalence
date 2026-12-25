"""Check request boundaries, child jobs and durable worker effects."""

import threading
import unittest
from functools import partial
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from equivalence.flows import compare_case
from equivalence.jobs import drain
from equivalence.recording import _Target
from equivalence.services import service_capture

REQUEST = {"method": "POST", "path": "/reports"}
HTTP = {"status": 202, "body": {"accepted": True}}


def state(stage=0):
    return {"reports": {"[8]": {"id": 8, "stage": stage}}}


def job(key, kind="render"):
    return {"id": key, "kind": kind, "args": {"report": 8}}


def done(message, **changes):
    return {
        "token": message["token"],
        "id": message["job"]["id"],
        "status": "completed",
        "sql": [],
        "jobs": [],
        **changes,
    }


def measure(capture, worker, snapshot=state, **fields):
    def dispatch(_):
        return {"http": HTTP, "sql": [], **fields}

    return _Target(dispatch, snapshot, capture, worker, 1).measure(REQUEST).record()


class JobTests(unittest.TestCase):
    def test_nested_jobs_record_each_transition_and_parent(self):
        stages = iter([2, 3, 4])

        def work(message):
            kind = message["job"]["kind"]
            if kind == "render":
                return done(
                    message,
                    jobs=[job("c", "deliver")],
                    sql=[
                        {"sql": "UPDATE reports SET stage=? WHERE id=?", "args": [2, 8]}
                    ],
                )
            if kind == "deliver":
                return done(
                    message, status="failed", attempts=2, result={"reason": "offline"}
                )
            return done(message)

        log, final = drain(
            [job("a"), job("b", "audit")],
            work,
            lambda: state(next(stages)),
            state(),
            state(1),
            3,
        )
        self.assertEqual(final, state(4))
        self.assertEqual(log["foreground"]["reports"]["[8]"]["after"]["stage"], 1)
        events = log["events"]
        self.assertEqual(
            [(e["kind"], e["parent"]) for e in events],
            [("render", None), ("audit", None), ("deliver", 0)],
        )
        for stage, event in enumerate(events, 1):
            self.assertNotIn("id", event)
            self.assertNotIn("token", event)
            self.assertEqual(event["args"], {"report": 8})
            row = event["state"]["reports"]["[8]"]
            self.assertEqual(
                (row["before"]["stage"], row["after"]["stage"]), (stage, stage + 1)
            )
        self.assertEqual(
            events[0]["mysql"]["effects"], [{"kind": "update", "tables": ["reports"]}]
        )
        self.assertEqual(events[2]["status"], "failed")
        self.assertEqual(events[2]["attempts"], 2)
        self.assertEqual(events[2]["result"], {"reason": "offline"})

    def test_job_ids_are_local_but_durable_worker_results_are_compared(self):
        with service_capture() as capture:

            def run(key, stage):
                snapshot = iter([state(), state(1), state(stage)]).__next__
                return measure(capture, done, snapshot, jobs=[job(key)])

            left = run("a", 2)
            self.assertEqual(compare_case(left, run("b", 2))["result"], "match")
            layers = compare_case(left, run("b", 3))["layers"]
            self.assertEqual(layers["http"]["result"], "match")
            self.assertEqual(layers["jobs"]["result"], "different")
            self.assertEqual(layers["state"]["result"], "different")

    def test_reject_incomplete_descriptors_cycles_and_fanout(self):
        for roots, children, limit, expected in [
            ([job("")], [], 1, []),
            ([job("a"), job("a")], [], 2, ["a"]),
            ([job("a")], [job("a")], 2, ["a"]),
            ([job("a"), job("b")], [], 1, []),
            ([job("a")], [job("b"), job("c")], 2, ["a"]),
        ]:
            with self.subTest(roots=roots, children=children):
                calls = []

                def work(message, calls=calls, children=children):
                    calls.append(message["job"]["id"])
                    return done(message, jobs=children)

                with self.assertRaises(ValueError):
                    drain(roots, work, state, state(), state(), limit)
                self.assertEqual(calls, expected)

    def test_incomplete_worker_evidence_never_proves_saved_state(self):
        for changes in [
            {"id": "other"},
            {"token": "unrelated"},
            {"jobs": None},
            {"status": "pending"},
            {"attempts": False},
            {"attempts": 0},
            {"issues": {"redis": "missing reply"}},
            {"sql": [{"error": True}]},
        ]:
            with self.subTest(changes=changes), service_capture() as capture:
                record = measure(capture, partial(done, **changes), jobs=[job("a")])
                self.assert_unobserved(record)

    def test_missing_queue_or_worker_is_not_an_empty_queue(self):
        with service_capture() as capture:
            self.assert_unobserved(measure(capture, done))
            self.assert_unobserved(measure(capture, None, jobs=[job("a")]))
            empty = measure(capture, done, jobs=[])
            self.assertEqual(empty["jobs"]["events"], [])
            self.assertEqual(compare_case(empty, empty)["result"], "match")

    def assert_unobserved(self, record):
        result = compare_case(record, record)
        self.assertEqual(result["result"], "unknown")
        self.assertEqual(result["layers"]["http"]["result"], "match")
        for name in ("jobs", "state"):
            self.assertEqual(result["layers"][name]["result"], "unknown")

    def test_worker_only_search_is_attributed_to_the_job(self):
        class Counts(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"count":8}')

        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), Counts))
        thread = threading.Thread(
            target=server.serve_forever, args=(0.05,), daemon=True
        )
        thread.start()
        self.addCleanup(thread.join, 1)
        self.addCleanup(server.shutdown)
        with service_capture(search_port=server.server_port) as capture:

            def work(message):
                url = urlsplit(capture.env["EQUIV_SEARCH_URL"])
                conn = HTTPConnection(url.hostname, url.port, timeout=2)
                try:
                    conn.request("GET", "/pages/_count")
                    self.assertEqual(conn.getresponse().read(), b'{"count":8}')
                finally:
                    conn.close()
                return done(message)

            record = measure(capture, work, jobs=[job("a")])
            self.assertEqual(record["issues"], {})
            self.assertEqual(record["search"]["calls"], [])
            calls = record["jobs"]["events"][0]["search"]["calls"]
            self.assertEqual(calls[0]["result"], {"count": 8})
            idle = measure(capture, done, jobs=[job("b")])
            self.assertIn("search", idle["issues"])
