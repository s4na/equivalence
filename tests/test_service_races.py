"""Offline regression tests for outcomes spanning independent stores."""

import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from equivalence.cli import main
from equivalence.flows import compare_case
from equivalence.model import Unsupported
from equivalence.parallel import execute, run_cases
from equivalence.race_scope import document, observed, redis_keys, search_call
from equivalence.races import assess

JOBS = [{"kind": "publish", "args": [n]} for n in (1, 2)]
SPEC = {
    "jobs": JOBS,
    "checkpoints": ["loaded"],
    "mysql": False,
    "targets": {"redis": ["current"], "search": ["items/9"]},
}


def job(n):
    return {
        "status": "completed",
        "attempts": 1,
        "result": None,
        "checkpoints": ["loaded"],
        "mysql": {"statements": [], "effects": []},
        "services": {
            "redis": [
                {"command": "SET", "args": ["current", str(n)], "db": 0, "result": "OK"}
            ],
            "search": [
                {
                    "method": "PUT",
                    "path": "/items/_doc/9",
                    "body": {"n": n},
                    "status": 200,
                    "result": {"result": "updated"},
                }
            ],
        },
    }


def trial(cache, index, order=None):
    return {
        "initial": "1" * 64,
        "state": {},
        "events": [job(1), job(2)],
        "services": {
            "redis": {"before": {"current": "0"}, "after": {"current": str(cache)}},
            "search": {
                "before": {"items/9": {"n": 0}},
                "after": {"items/9": {"n": index}},
            },
        },
        **({"order": order} if order is not None else {}),
    }


def capture(cache, index):
    serial = [trial(n, n, order) for n, order in [(2, [0, 1]), (1, [1, 0])] * 2]
    parallel = [trial(1, 1), trial(cache, index)]
    return {
        "profile": "services+races",
        "scenario": deepcopy(SPEC),
        "initial": "1" * 64,
        "issues": {},
        "serial": serial,
        "parallel": parallel,
        **assess(SPEC, serial, parallel),
    }


class ServiceRaces(unittest.TestCase):
    def test_one_order_must_explain_both_stores(self):
        a, b = capture(1, 1), capture(2, 2)
        self.assertEqual(a["result"], "consistent")
        self.assertEqual(
            compare_case(a, b, required=["redis", "search"])["result"], "match"
        )
        split = capture(1, 2)
        self.assertEqual(split["result"], "conflict")
        self.assertEqual(
            split["conflicts"],
            [
                {
                    "trial": 1,
                    "excluded": [
                        {"order": [0, 1], "paths": ["/services/redis/after/current"]},
                        {"order": [1, 0], "paths": ["/services/search/after/items~19"]},
                    ],
                }
            ],
        )
        row = compare_case(a, split)
        self.assertEqual(row["result"], "different")
        self.assertEqual(row["layers"]["races"]["result"], "different")
        for layer in ("redis", "search"):
            self.assertEqual(row["layers"][layer]["result"], "match")
        self.assertEqual(compare_case(split, split)["result"], "unknown")

    def test_layer_conflicts_and_typed_sources(self):
        safe = capture(1, 1)
        for cache, index, service in (("lost", 2, "redis"), (1, True, "search")):
            row = capture(cache, index)
            self.assertEqual(row["result"], "conflict")
            result = compare_case(safe, row)
            self.assertEqual(result["layers"][service]["paths"], ["/conflict"])
            self.assertEqual(result["impact"], "behavior")

    def test_conflicts_in_different_stores_remain_distinguishable(self):
        row = compare_case(capture(3, 2), capture(2, 3), required=["redis", "search"])
        self.assertEqual(row["result"], "different")
        self.assertEqual(row["not_recorded"], [])
        for layer in ("redis", "search"):
            self.assertEqual(row["layers"][layer]["paths"], ["/conflict"])

    def test_later_incomplete_trace_does_not_erase_a_conflict(self):
        baseline = capture(1, 1)
        runs = [*baseline["serial"], trial(1, 2), trial(1, 1)]
        runs[-1]["events"][1]["services"].update(redis=[], search=[])
        states, groups = [], []
        for run in runs:
            states.extend(
                {k: v[when] for k, v in run["services"].items()}
                for when in ("before", "after")
            )
            if "order" in run:
                groups.extend([run["events"][i]] for i in run["order"])
            else:
                groups.append(run["events"])
        with (
            patch("equivalence.parallel._group", side_effect=groups),
            patch(
                "equivalence.service_state.snapshot", side_effect=[*states, states[0]]
            ),
        ):
            row = execute(SPEC, None, lambda: None, None)
        self.assertIn("races", row["issues"])
        self.assertEqual(row["result"], "conflict")
        self.assertEqual(len(row["parallel"]), 1)
        self.assertEqual(len(row["conflicts"]), 1)

    def test_incomplete_or_unattributed_work_cannot_match(self):
        for edit in (
            lambda t: t.pop("services"),
            lambda t: t["services"]["redis"]["before"].update(current="other"),
            lambda t: t["services"]["search"]["after"].clear(),
            lambda t: t["events"][1].pop("services"),
            lambda t: t["events"][0]["services"].pop("redis"),
            lambda t: t["events"][1]["services"]["redis"][0].update(db=1),
            lambda t: t["events"][0]["services"]["search"][0].update(status=500),
            lambda t: t["events"][0]["services"]["search"][0].update(
                path="/other/_doc/9"
            ),
            lambda t: t["events"][0]["services"]["redis"][0].update(
                args=["other", "1"]
            ),
            lambda t: t["events"][0]["services"]["redis"][0].pop("result"),
            lambda t: t["events"][1]["mysql"]["statements"].append("SELECT 1"),
            lambda t: t["events"][1]["services"].update(redis=[], search=[]),
            lambda t: [e["services"].update(search=[]) for e in t["events"]],
            lambda t: [
                e["services"]["redis"][0].update(command="GET", args=["current"])
                for e in t["events"]
            ],
        ):
            with self.subTest(line=edit.__code__.co_firstlineno):
                row = capture(1, 1)
                edit(row["parallel"][0])
                self.assertEqual(compare_case(row, row)["result"], "unknown")

    def test_untouched_declared_targets_need_evidence_too(self):
        row = capture(1, 1)
        row["scenario"]["targets"]["redis"].append("other")
        for run in row["serial"] + row["parallel"]:
            for state in run["services"]["redis"].values():
                state["other"] = None
        self.assertEqual(compare_case(row, row)["result"], "unknown")

    def test_different_initial_data_is_not_a_behavior_difference(self):
        a, b = capture(1, 1), capture(1, 1)
        for run in b["serial"] + b["parallel"]:
            run["services"]["redis"]["before"]["current"] = "new"
        self.assertEqual(compare_case(a, b)["result"], "unknown")

    def test_invalid_targets_rejected_before_reset(self):
        cases = {"publish": {"jobs": JOBS, "checkpoints": ["loaded"]}}
        with patch("equivalence.parallel.subprocess.run") as reset:
            for options in (
                {},
                {"redis_port": 123},
                {"search_docs": ["items/9"]},
                {"search_port": 123, "search_docs": ["*/9"]},
                {
                    "redis_port": 123,
                    "redis_keys": ["k"],
                    "search_port": 123,
                    "search_docs": ["i/1"],
                },
            ):
                with self.assertRaises(Unsupported):
                    run_cases(cases, "driver", None, "reset", **options)
            reset.assert_not_called()

    def test_bounded_redis_commands(self):
        self.assertEqual(
            redis_keys(0, "MSET", ["a", "x", "b", "y"], ["a", "b"]), ["a", "b"]
        )
        for command, args in (
            ("MSET", ["a", "x", "b", "y"]),
            ("DEL", ["a", "b"]),
            ("SET", ["a", "x", "EX", "1"]),
            ("PEXPIRE", ["a", "50"]),
        ):
            with self.assertRaises(ValueError):
                redis_keys(0, command, args, ["a"])

    def test_versioned_document_writes_bind_to_the_observed_version(self):
        targets, versions = ["items/9"], {}
        path = "/items/_doc/9"
        result = {
            "_index": "items",
            "_id": "9",
            "_seq_no": 12,
            "_primary_term": 1,
            "found": True,
            "_source": {"n": 3},
        }
        read = search_call("GET", path, None, 200, result, targets, versions)
        self.assertEqual(read["result"], {"found": True, "_source": {"n": 3}})
        conflict = {"error": {"type": "version_conflict_engine_exception"}}

        def replace(sequence):
            return search_call(
                "PUT",
                f"{path}?if_seq_no={sequence}&if_primary_term=1",
                {"n": 4},
                409,
                conflict,
                targets,
                versions,
            )

        self.assertRaises(ValueError, replace, 11)
        rejected = replace(12)
        self.assertNotIn("12", rejected["path"])
        self.assertEqual(
            observed("search", [read, rejected], targets), (set(targets), set())
        )
        for bad in (
            "/other/_doc/9",
            "/items/_doc/10",
            "/items/_search",
            path + "?pipeline=other",
        ):
            with self.assertRaises(ValueError):
                document("PUT", bad, targets)

    def test_cli_displays_real_layer_evidence(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        a, b, html = [root / name for name in ("left.json", "right.json", "diff.html")]
        a.write_text(json.dumps({"write": capture(1, 1)}))
        b.write_text(json.dumps({"write": capture(1, 3)}))
        self.assertEqual(
            main(
                [
                    "flows",
                    "--left",
                    str(a),
                    "--right",
                    str(b),
                    "--html",
                    str(html),
                    "--require-layer",
                    "search",
                ]
            ),
            1,
        )
        self.assertIn("search · different", html.read_text())
        self.assertIn("items~19", html.read_text())
