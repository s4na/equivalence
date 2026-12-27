"""Evidence must come from the requested action, with a consistent recording."""

import unittest
from copy import deepcopy
from unittest.mock import patch

from equivalence.boundaries import (
    Candidates,
    Operation,
    coverage,
    observed,
    rails_candidates,
    statement_operations,
)
from equivalence.interventions import collect
from equivalence.model import Unsupported
from equivalence.reconcile import reconcile
from equivalence.reconcile_dispatch import Dispatch
from equivalence.reconcile_trials import influence_edges, paired_trials
from equivalence.recording import Sample

READ = Operation("mysql", "read", "gauges")
FIELD = Operation("http", "field", "/items/*/score")
TRACE = {
    "route": {"pattern": "GET /gauges/:id"},
    "nodes": [{"line": 12, "file": "app.rb"}],
    "queries": [
        {
            "node": 0,
            "kind": "read",
            "operation": "find",
            "model": "Gauge",
            "inputs": ["id"],
            "receiver_inputs": [],
        }
    ],
    "outputs": [
        {
            "node": 0,
            "field": FIELD.target,
            "inputs": ["rank"],
            "guard_inputs": ["id"],
            "paths": {"id": []},
        }
    ],
    "gaps": [],
}


def sample():
    tables = {"gauges": {"1": {"score": 3}}}
    raw = {
        "http": {"status": 200, "body": {"items": [{"score": 3}]}},
        "sql": [{"sql": "SELECT score FROM gauges WHERE id=?", "args": [1]}],
    }
    return Sample({"method": "GET", "path": "/gauges/1"}, raw, tables, tables).record()


class Operations(unittest.TestCase):
    def test_subquery_lock_and_write_preserve_roles(self):
        actual = statement_operations(
            "INSERT INTO history SELECT score FROM gauges g JOIN zones z ON g.z=z.id"
        )
        self.assertEqual(
            actual,
            [
                Operation("mysql", "insert", "history"),
                READ,
                Operation("mysql", "read", "zones"),
            ],
        )
        self.assertEqual(
            statement_operations("SELECT * FROM gauges FOR UPDATE"),
            [READ, Operation("mysql", "lock", "gauges")],
        )
        self.assertEqual(
            statement_operations("UPDATE gauges SET score=2"),
            [Operation("mysql", "update", "gauges")],
        )
        self.assertEqual(
            statement_operations("UPDATE LOW_PRIORITY gauges SET score=?"),
            [Operation("mysql", "update", "gauges")],
        )
        self.assertEqual(
            statement_operations("DELETE FROM gauges WHERE id=2"),
            [Operation("mysql", "delete", "gauges")],
        )
        for statement in (
            "WITH g AS (SELECT * FROM gauges) SELECT * FROM g",
            "SELECT * FROM gauges; DELETE FROM gauges",
            "SELECT * FROM gauges /*! JOIN zones */",
            "UPDATE gauges g JOIN zones z ON g.z=z.id SET g.score=2",
        ):
            with self.assertRaises(Unsupported):
                statement_operations(statement)

    def test_cached_and_search_calls_keep_positions_and_index(self):
        capture = {
            "redis": {"calls": [{"command": "get"}, {"command": "GET"}]},
            "search": {"calls": [{"path": "/events/_search?q=x", "method": "GET"}]},
        }
        layers = {"redis": {}, "search": {}}
        self.assertEqual(
            observed(capture, layers),
            (
                {
                    Operation("redis", "command", "GET"): [0, 1],
                    Operation("search", "search", "events"): [0],
                },
                set(layers),
                [],
            ),
        )
        for invalid in (
            None,
            [],
            {},
            {"calls": [None]},
            {"calls": [{"path": "/_search"}]},
        ):
            self.assertEqual(observed({"search": invalid}, {"search": {}})[1], set())

    def test_convention_override_and_unmeasured_are_distinct(self):
        source = rails_candidates(TRACE, {"Gauge": "device_stats"})
        projection = observed(sample(), {"http": {}})
        report = coverage(source, projection)
        self.assertEqual(set(report["coverage"]), {"both", "unmeasured"})
        missing = report["coverage"]["unmeasured"][0]
        self.assertEqual(missing["target"], "device_stats")
        self.assertEqual(missing["sites"][0]["table_source"], "explicit")
        self.assertEqual(report["coverage"]["both"][0]["target"], FIELD.target)

    def test_array_marker_does_not_match_numeric_object_keys(self):
        trial = {
            "source": "path.slug",
            "influence": {"http": ["/body/items/0/score"], "mysql": ["/statements/0"]},
        }
        spec = {"request": {"path": "/gauges/{slug}"}}
        source = rails_candidates(TRACE, {})
        baseline = ({}, {READ: [0, 1]})
        for body, expected in (
            ({"items": {"0": {"score": 1}}}, []),
            ({"items": [{"score": 1}]}, ["guard", "via_query"]),
        ):
            current = (body, {READ: [1]})
            result = influence_edges(trial, spec, TRACE, source, baseline, current)
            self.assertEqual(result["measured_edges"][0]["candidates"], expected)
            self.assertEqual(
                [
                    (r["phase"], r["call"], r["candidates"])
                    for r in result["query_edges"]
                ],
                [("baseline", 0, ["app.rb:12"])],
            )
        current = ({"items": [{"score": 1}]}, {READ: [1]})
        for key in ("/redis/x", "baseline"):
            unrelated = {**trial, "source": key}
            self.assertEqual(
                influence_edges(unrelated, spec, TRACE, source, baseline, current),
                {"measured_edges": [], "query_edges": []},
            )
        other = {**trial, "source": "query.rank"}
        result = influence_edges(other, spec, TRACE, source, baseline, current)
        self.assertEqual(result["query_edges"][0]["candidates"], [])

    def test_unverified_trial_keeps_both_controls_but_neither_record(self):
        spec = {"request": {"method": "GET", "path": "/gauges/1"}}
        fixture = {"tables": {"gauges": {"1": {"score": 3}}}}
        changes = {"/tables/gauges/1/score": [5]}

        def capture(request, initial):
            tables = initial["tables"]
            raw = {"http": {"status": 200, "body": {}}, "sql": []}
            return initial, Sample(request, raw, tables, tables).record()

        left = collect(spec, fixture, changes, capture)
        right = deepcopy(left)
        right["samples"]["1"].pop()
        paired = paired_trials(left, right)
        self.assertEqual(list(paired), ["0", "1"])
        self.assertEqual(len(paired["0"][0]), 2)
        records, controls = paired["1"]
        self.assertIsNone(records)
        self.assertEqual([row["result"] for row in controls], ["unchanged", "unknown"])
        right["changes"] = {"/tables/gauges/1/score": [6]}
        with self.assertRaisesRegex(Unsupported, "incompatible intervention plans"):
            paired_trials(left, right)


class Reconciliation(unittest.TestCase):
    def run_case(self, left, right, *, go=None, concrete=None):
        with (
            patch("equivalence.reconcile.trace_rails", return_value=TRACE),
            patch(
                "equivalence.reconcile_dispatch.resolve_route",
                return_value=concrete or TRACE["route"],
            ),
            patch(
                "equivalence.reconcile.go_boundaries.go_candidates",
                return_value=go or rails_candidates(TRACE, {}),
            ),
        ):
            result = reconcile(
                None, None, TRACE["route"]["pattern"], {"one": left}, {"one": right}
            )
        row = result["observations"][0]
        self.assertEqual(result["counts"], {row["result"]: 1})
        return row

    def test_unknown_for_contradictory_recordings(self):
        for fields in (
            {"mysql": {"statements": ["bad sql"]}},
            {"order": {"events": [{"kind": "insert"}]}},
            {"state": {"gauges": {}}},
            {"redis": {"calls": [{}]}},
            {"search": {"calls": [{"path": "/index/_search"}]}},
        ):
            with self.subTest(fields=fields):
                left, right = sample(), sample()
                for key in fields.keys() & {"redis", "search"}:
                    left[key] = {"calls": []}
                right.update(fields)
                row = self.run_case(left, right)
                self.assertEqual(row["result"], "unknown")
                self.assertEqual(row["runtime"]["result"], "unknown")
                self.assertEqual(set(row["rails"]["coverage"]), {"both"})
                right["http"]["status"] = 404
                self.assertEqual(self.run_case(left, right)["result"], "different")

    def test_shared_digest_cannot_override_conflicting_initial_rows(self):
        pair = [sample(), sample()]
        for score, record in enumerate(pair):
            record["state"] = {
                "gauges": {"1": {"before": {"score": score}, "after": {"score": 5}}}
            }
        self.assertEqual(self.run_case(*pair).get("reason"), "conflicting initial rows")

    def test_route_cache_is_shared_between_cases_only_within_one_comparison(self):
        pair = [sample(), sample()]
        route = TRACE["route"]
        with patch(
            "equivalence.reconcile_dispatch.resolve_route",
            side_effect=[route, {"pattern": "GET /gauges/new"}],
        ) as resolve:
            first = Dispatch(None, route, (), [])
            self.assertIsNone(first.mismatch(pair))
            self.assertIsNone(first.mismatch(pair))
            resolve.assert_called_once_with(None, "GET /gauges/1", ())
            second = Dispatch(None, route, (), [])
            self.assertEqual(
                second.mismatch(pair),
                "request dispatch does not identify the selected action",
            )

    def test_evidence_is_local_to_one_dispatch(self):
        record = sample()
        for path in ("/gauges/:id", "/gauges/{slug}", "/gauges/..", "/gauges//1"):
            record["request"]["path"] = path
            self.assertEqual(self.run_case(record, record)["result"], "unknown")
        self.assertEqual(
            self.run_case(sample(), sample(), concrete={"pattern": "GET /gauges/new"})[
                "result"
            ],
            "unknown",
        )
        go = Candidates(overlaps=["GET /gauges/1"])
        self.assertEqual(
            self.run_case(sample(), sample(), go=go).get("reason"),
            "ambiguous Go dispatch",
        )
        self.assertEqual(self.run_case(sample(), None)["result"], "unknown")

    def test_runtime_only_is_a_gap_and_source_only_is_not_a_difference(self):
        go = rails_candidates(TRACE, {})
        go.add(Operation("mysql", "read", "rare"), "query.go:4")
        row = self.run_case(sample(), sample(), go=go)
        self.assertEqual(row["result"], "match")
        self.assertEqual(row["go"]["coverage"]["source_only"][0]["target"], "rare")
        del go.sites[READ]
        row = self.run_case(sample(), sample(), go=go)
        self.assertEqual(row["result"], "unknown")
        self.assertEqual(
            row["go"]["coverage"]["runtime_only"], [{**READ.describe(), "calls": [0]}]
        )
        self.assertEqual(row["runtime"]["result"], "match")

    def test_job_contradiction_alone_is_not_a_difference(self):
        left = sample()
        left["jobs"] = {"events": [], "foreground": {}}
        right = deepcopy(left)
        right["jobs"]["foreground"] = {
            "gauges": {"1": {"before": {"score": 1}, "after": {"score": 4}}}
        }
        self.assertEqual(self.run_case(left, right)["runtime"]["result"], "unknown")
