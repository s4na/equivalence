"""A witnessed change requires both a controlled fixture and repeatable output."""

import json
import unittest
from copy import deepcopy
from urllib.parse import parse_qs, urlsplit

from equivalence.interventions import assess, cases, collect
from equivalence.model import Unsupported
from equivalence.recording import Sample
from equivalence.snapshots import evidence

SPEC = {"request": {"method": "GET", "path": "/readings"}}
TABLES = {"meters": {"1": {"scale": 2, "unused": 2, "counter": 0}}}
FIXTURE = {
    "tables": TABLES,
    "redis": {"key/~": "cold"},
    "search": {"labels/9": {"names": ["first"]}},
}
SCALE = "/tables/meters/1/scale"
IGNORED = "/tables/meters/1/unused"
CACHE = "/redis/key~1~0"
DOCUMENT = "/search/labels~19/names/0"


def capture(request, fixture):
    tables = fixture["tables"]
    body = {
        "score": tables["meters"]["1"]["scale"],
        "tags": fixture["search"]["labels/9"]["names"],
        "cached": fixture["redis"]["key/~"] == "hot",
    }
    record = evidence({"meters": ["counter", "scale", "unused"]}, tables, tables)
    return fixture, {
        **record,
        "request": request,
        "http": {"status": 200, "body": body},
    }


def measured(request, fixture):
    before = fixture["tables"]
    scale = before["meters"]["1"]["scale"]
    after = deepcopy(before)
    after["meters"]["1"]["counter"] = scale + 1
    raw = {
        "http": {"status": 204, "body": None},
        "sql": [{"sql": "UPDATE meters SET counter=? WHERE id=1", "args": [scale + 1]}],
        "redis": {"calls": [{"command": "GET", "result": fixture["redis"]["key/~"]}]},
        "search": {
            "calls": [
                {
                    "method": "POST",
                    "path": "/labels/_search",
                    "names": fixture["search"]["labels/9"]["names"],
                }
            ]
        },
    }
    return fixture, Sample(request, raw, before, after).record()


class Interventions(unittest.TestCase):
    def test_singles_keep_duplicate_order_and_omit_two_factor_changes(self):
        spec = {
            "request": {"method": "POST", "path": "/meters/{code}"},
            "query": {"mode + level": {"type": "boolean"}},
            "path": {"code": {"type": "enum", "values": ["a", "b"]}},
            "body": {"read": {"type": "boolean"}},
        }
        seen = set()
        for _, source, request, _ in cases(spec, FIXTURE, {}):
            url = urlsplit(request["path"])
            values = tuple(
                parse_qs(url.query, keep_blank_values=True).get("mode + level", ())
            )
            seen.add(values)
            if source != "query.mode + level":
                self.assertEqual(values, ("true",))
            if source != "path.code":
                self.assertEqual(url.path, "/meters/a")
            if source != "body.read":
                self.assertEqual(json.loads(request["data"]), {"read": True})
        self.assertIn(("true", "false"), seen)
        self.assertIn(("false", "true"), seen)
        self.assertIn((), seen)

    def test_before_images_and_measurements_are_isolated(self):
        calls = []
        shared_response = {}

        def observe(request, fixture):
            calls.append(fixture["tables"]["meters"]["1"]["scale"])
            old, record = capture(request, fixture)
            shared_response.update(record["http"])
            record["http"] = shared_response
            return old, record

        plan = collect(SPEC, FIXTURE, {SCALE: [8]}, observe)
        self.assertEqual(calls, [2, 2, 8, 8])
        shared_response["body"] = {"score": -1}
        self.assertEqual(plan["samples"]["0"][0]["record"]["http"]["body"]["score"], 2)
        self.assertEqual(assess(plan)["counts"], {"changed": 1})

    def test_offline_replay_derives_paths_without_comparing_hidden_values(self):
        sources = {SCALE: [9], IGNORED: [9], CACHE: ["hot"], DOCUMENT: ["new"]}
        saved = collect(SPEC, FIXTURE, sources, capture)
        # Reordering object keys must not reassign intervention IDs.
        report = assess(json.loads(json.dumps(saved, sort_keys=True)))
        self.assertEqual(report["result"], "observed")
        self.assertEqual(report["counts"], {"changed": 3, "unchanged": 1})
        self.assertEqual(
            {row["source"]: row["influence"] for row in report["trials"]},
            {
                SCALE: {"http": ["/body/score"]},
                IGNORED: {},
                CACHE: {"http": ["/body/cached"]},
                DOCUMENT: {"http": ["/body/tags/0"]},
            },
        )

    def test_mysql_service_calls_and_only_changed_columns(self):
        bundle = collect(
            SPEC,
            FIXTURE,
            {SCALE: [3], IGNORED: [3], CACHE: ["hot"], DOCUMENT: ["next"]},
            measured,
        )
        result = assess(bundle)
        self.assertEqual(result["result"], "observed")
        by_source = {r["source"]: r["influence"] for r in result["trials"]}
        self.assertEqual(by_source[SCALE]["state"], ["/meters/1/after/counter"])
        self.assertEqual(by_source[SCALE]["mysql"], ["/statements/0"])
        self.assertEqual(by_source[CACHE], {"redis": ["/calls/0/result"]})
        self.assertEqual(by_source[DOCUMENT], {"search": ["/calls/0/names/0"]})
        # A write to another field on the same row does not read unused.
        self.assertEqual(by_source[IGNORED], {})

    def _jobs(self):
        plan = collect(SPEC, FIXTURE, {SCALE: [3]}, measured)
        for pair in plan["samples"].values():
            for capture_row in pair:
                record = capture_row["record"]
                record["jobs"] = {
                    "foreground": {},
                    "events": [
                        {
                            "kind": "tally",
                            "parent": None,
                            "args": [],
                            "status": "completed",
                            "attempts": 1,
                            "mysql": {"statements": [], "effects": []},
                            "state": deepcopy(record["state"]),
                        }
                    ],
                }
        return plan

    def test_inconsistent_job_effects_are_unknown(self):
        plan = self._jobs()
        row = assess(plan)["trials"][0]
        self.assertEqual(
            row["influence"]["jobs"], ["/events/0/state/meters/1/after/counter"]
        )
        for sample in plan["samples"]["1"]:
            sample["record"]["jobs"]["events"][0]["state"] = {}
        self.assertEqual(assess(plan)["result"], "unknown")

    def test_repeated_malformed_job_events_are_unknown(self):
        for broken in (
            {"redis": None},
            {"search": []},
            {"redis": {"calls": [{}]}},
            {"search": {"calls": [{"path": "/labels/_search"}]}},
            {"issues": {"mysql": "broken"}},
            {"issues": []},
            {"kind": "  "},
            {"order": {"events": []}},
            {"mysql": {"statements": [], "effects": [], "issues": "broken"}},
            {"mysql": {"statements": [], "effects": [{"kind": "update"}]}},
        ):
            with self.subTest(broken=broken):
                plan = self._jobs()
                for sample in plan["samples"]["1"]:
                    sample["record"]["jobs"]["events"][0].update(broken)
                report = assess(plan)
                self.assertEqual(report["baseline"]["result"], "stable")
                self.assertEqual(report["trials"][0]["result"], "unknown")
                self.assertNotIn("influence", report["trials"][0])

    def test_job_order_and_execution_gaps_are_checked(self):
        plan = self._jobs()
        for pair in plan["samples"].values():
            for sample in pair:
                events = sample["record"]["jobs"]["events"]
                child = {**events[0], "state": {}, "parent": 0}
                events.extend([child, {**child, "parent": 1}])
        self.assertEqual(assess(plan)["result"], "observed")
        for sample in plan["samples"]["1"]:
            sample["record"]["jobs"]["events"][-1]["parent"] = None
        self.assertEqual(assess(plan)["result"], "unknown")
        for sample in plan["samples"]["0"]:
            sample["record"]["jobs"]["issues"] = {"jobs": "missing reply"}
        self.assertEqual(assess(plan)["baseline"]["result"], "unknown")

    def test_repeated_malformed_captures_do_not_establish_influence(self):
        for broken in (
            {"order": {"events": []}},
            {"mysql": {"statements": ["not a query"]}},
            {"redis": {"calls": [{}]}},
            {"search": {"calls": "unknown"}},
            {"projection": "adapter", "params": {}, "assembly": {}, "links": {}},
        ):
            plan = collect(SPEC, FIXTURE, {IGNORED: [4]}, measured)
            for pair in plan["samples"].values():
                for sample in pair:
                    sample["record"].update(broken)
            with self.subTest(broken=broken):
                self.assertEqual(assess(plan)["result"], "unknown")

    def test_unknown_baseline_invalidates_all_trials(self):
        for reason in (
            "missing",
            "unstable",
            "missing repeat",
            "gap",
            "second request",
        ):
            bundle = collect(SPEC, FIXTURE, {SCALE: [3, 4]}, capture)
            pair = bundle["samples"]["0"]
            if reason == "missing":
                del bundle["samples"]["0"]
            elif reason == "unstable":
                pair[1]["record"]["http"]["status"] = 403
            elif reason == "missing repeat":
                pair.pop()
            elif reason == "gap":
                for sample in pair:
                    sample["record"]["issues"] = {"state": "incomplete"}
            else:
                pair[1]["record"]["request"]["path"] = "/other"
            with self.subTest(reason=reason):
                report = assess(bundle)
                self.assertEqual(report["baseline"]["result"], "unknown")
                self.assertEqual(report["counts"], {"unknown": 2})

    def test_missing_publication_evidence_is_not_an_influence(self):
        plan = collect(SPEC, FIXTURE, {IGNORED: [4]}, measured)
        for key, pair in plan["samples"].items():
            for sample in pair:
                record = sample["record"]
                record["jobs"] = {"foreground": record["state"], "events": []}
                if key == "0":
                    record["jobs"]["enqueues"] = []
        self.assertEqual(assess(plan)["result"], "unknown")

    def test_replay_invalidates_only_the_unreliable_trial(self):
        for problem in (
            "missing",
            "state",
            "digest",
            "request",
            "repeat",
            "confounded",
            "scope",
            "headers",
            "before",
            "columns",
        ):
            with self.subTest(problem=problem):
                plan = collect(SPEC, FIXTURE, {SCALE: [3, 4]}, capture)
                samples = plan["samples"]
                if problem == "missing":
                    del samples["1"]
                elif problem == "repeat":
                    samples["1"][1]["record"]["http"]["body"] = None
                else:
                    for sample in samples["1"]:
                        record = sample["record"]
                        if problem == "digest":
                            record["initial"] = "0" * 64
                        elif problem == "state":
                            del record["state"]
                        elif problem == "request":
                            record["request"]["path"] = "/other"
                        elif problem == "scope":
                            record["selection"] = "limited-v2"
                        elif problem == "headers":
                            record["http"]["headers"] = {}
                        elif problem == "before":
                            record["state"] = {
                                "meters": {
                                    "1": {
                                        "before": TABLES["meters"]["1"],
                                        "after": None,
                                    }
                                }
                            }
                        elif problem == "columns":
                            record["scope"]["meters"].remove("unused")
                        else:
                            sample["before"]["search"]["labels/9"]["names"][0] = (
                                "different"
                            )
                report = assess(plan)
                self.assertEqual(report["counts"], {"unknown": 1, "changed": 1})
                self.assertEqual(report["result"], "unknown")
                self.assertNotIn("influence", report["trials"][0])
                self.assertEqual(report["trials"][1]["case"], "2")

    def test_plan_is_validated_before_running_any_driver(self):
        for changes in (
            {},
            {CACHE: []},
            {SCALE: [2]},
            {IGNORED: [1, 1]},
            {SCALE: [3], DOCUMENT: [None, {}]},
            {"/tables/meters/1": [0]},
            {"redis/key": [0]},
            {"/redis/key~2": [0]},
            {"/search/labels~19/names/00": ["new"]},
            {"/tables/missing": [1]},
            {"/redis/key~1~0": [float("inf")]},
            {SCALE: [3, 4, 5]},
        ):
            with self.subTest(changes=changes), self.assertRaises(Unsupported):
                collect(
                    {**SPEC, "max_cases": 3},
                    FIXTURE,
                    changes,
                    lambda *_: self.fail("called driver with invalid plan"),
                )

    def test_boolean_and_integer_are_distinct(self):
        plan = collect(SPEC, FIXTURE, {SCALE: [1, True]}, capture)
        self.assertEqual(assess(plan)["counts"], {"changed": 2})
        for row in plan["samples"]["2"]:
            row["before"]["tables"]["meters"]["1"]["scale"] = 1
        self.assertEqual(assess(plan)["trials"][1]["result"], "unknown")

    def test_non_finite_and_nested_column_edits_cannot_reach_the_driver(self):
        for column, source in (
            (float("nan"), IGNORED),
            ({"factor": 2}, SCALE + "/factor"),
        ):
            fixture = deepcopy(FIXTURE)
            fixture["tables"]["meters"]["1"]["scale"] = column
            with self.subTest(column=column), self.assertRaises(Unsupported):
                collect(
                    SPEC, fixture, {source: [3]}, lambda *_: self.fail("driver ran")
                )
