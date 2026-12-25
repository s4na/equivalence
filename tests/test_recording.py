"""Check the generic recorder without any application-specific projection."""

import unittest
from copy import deepcopy

from equivalence.flows import compare_case, flows
from equivalence.model import Unsupported
from equivalence.recording import Sample, read_json, record_cases, with_sources


def sample(value=4, result=4):
    snapshot = {"lots": {"[1]": {"id": 1, "capacity": value, "spare": 4}}}
    raw = {
        "http": {"status": 200, "body": {"spaces": result}},
        "sql": [{"sql": "SELECT * FROM lots WHERE id=?", "args": [1]}],
    }
    return Sample(
        {"method": "GET", "path": "/lots/1"}, raw, snapshot, deepcopy(snapshot)
    )


def varied(value=5, result=5):
    return with_sources(
        sample(), sample(), [(sample(value, result), sample(value, result))]
    )


class RecordingTests(unittest.TestCase):
    def test_generic_layers_do_not_assume_other_services_were_observed(self):
        row = sample().record()
        report = flows({"one": row}, {"one": row})
        self.assertEqual(report["counts"], {"match": 1})
        self.assertEqual(
            set(report["layer_counts"]), {"mysql", "state", "order", "http"}
        )
        for field in ("state", "initial", "mysql", "order", "profile"):
            incomplete = row.copy()
            del incomplete[field]
            self.assertEqual(compare_case(row, incomplete)["result"], "unknown")
        self.assertEqual(compare_case(row, sample(5).record())["result"], "unknown")
        self.assertEqual(compare_case(row, varied())["result"], "unknown")

    def test_commit_is_checked_independently_of_the_observed_sql(self):
        stored = sample()
        # Same SQL and response, different persisted state (e.g. a trigger).
        stored.raw["sql"] = [{"sql": "UPDATE lots SET capacity=7", "args": []}]
        rolled_back = deepcopy(stored)
        stored.after["lots"]["[1]"]["capacity"] = 7
        row = compare_case(stored.record(), rolled_back.record())
        self.assertEqual(row["result"], "different")
        self.assertEqual(row["layers"]["mysql"]["result"], "match")
        self.assertEqual(row["layers"]["state"]["paths"], ["/lots"])

    def test_measure_both_the_path_and_the_value_after_a_change(self):
        direct = varied()
        (source,) = direct["sources"].values()
        self.assertEqual(source["source"], "lots.capacity")
        self.assertEqual(source["paths"], ["/body/spaces"])
        for other in (varied(result=4), varied(result=8)):
            row = compare_case(direct, other)
            self.assertEqual(row["layers"]["http"]["result"], "match")
            self.assertEqual(row["layers"]["sources"]["result"], "different")
        self.assertEqual(compare_case(direct, varied(6))["result"], "unknown")

    def test_invalid_trials_never_establish_a_match(self):
        for item in (
            "unstable",
            "write",
            "multiple",
            "bad_sql",
            "response",
            "request",
            "unchanged",
        ):
            with self.subTest(item=item):
                one, two = sample(5), sample(5)
                if item == "unstable":
                    two.raw["http"]["body"]["spaces"] = 0
                elif item == "write":
                    one.after["lots"]["[1]"]["capacity"] = 0
                elif item == "multiple":
                    for s in (one, two):
                        for state in (s.before, s.after):
                            state["lots"]["[1]"]["spare"] = 1
                elif item == "bad_sql":
                    del one.raw["sql"]
                elif item == "response":
                    one.raw["http"]["status"] = 404
                elif item == "request":
                    two.request["path"] = "/lots/2"
                else:
                    one, two = sample(), sample()
                record = with_sources(sample(), sample(), [(one, two)])
                self.assertIn("sources", record["issues"])
                self.assertEqual(compare_case(record, record)["result"], "unknown")

    def test_trial_only_lock_and_reported_gaps(self):
        changed = sample(5, 5)
        changed.raw["sql"][0]["sql"] += " FOR UPDATE"
        locked = with_sources(sample(), sample(), [(changed, changed)])
        self.assertEqual(compare_case(varied(), locked)["result"], "different")
        changed.raw["issues"] = {"mysql": "incomplete"}
        self.assertEqual(
            compare_case(changed.record(), changed.record())["result"], "unknown"
        )
        missing = with_sources(sample(), sample(), [(changed, changed)])
        self.assertEqual(compare_case(varied(), missing)["result"], "unknown")

    def test_invalid_trace_or_response(self):
        for invalid in (None, [{"sql": "BEGIN", "args": []}], [{"error": True}]):
            observation = sample()
            observation.raw["sql"] = invalid
            row = observation.record()
            self.assertEqual(compare_case(row, row)["result"], "unknown")
        failure = sample()
        failure.raw["http"]["status"] = 500
        self.assertEqual(
            compare_case(failure.record(), failure.record())["result"], "unknown"
        )

    def test_validate_before_starting_drivers(self):
        for path, method in (("//example.invalid", "GET"), ("/lots", "PUT")):
            with self.assertRaises(ValueError):
                record_cases(
                    {"case": {"method": method, "path": path}},
                    "unused",
                    "unused",
                    [("a", "b")],
                )
        for data in ('{"a":1,"a":2}', "0.1000000000000000001", "NaN"):
            with self.assertRaises(Unsupported):
                read_json(data)

    def test_service_ports_are_isolated_between_fixtures(self):
        for ports in (6379, [6379, 6379], [6379, 0]):
            with self.assertRaises(Unsupported):
                record_cases(
                    {"case": {"method": "GET", "path": "/lots"}},
                    "unused",
                    "unused",
                    [("another", "different")],
                    redis_port=ports,
                )
