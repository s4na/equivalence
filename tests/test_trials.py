"""Different observations survive missing and unstable experiment controls."""

import unittest
from copy import deepcopy

from equivalence.flows import compare_case
from equivalence.recording import Sample, with_sources


def get(active=0, status=200):
    db = {"flags": {"[1]": {"id": 1, "active": active}}}
    raw = {
        "http": {"status": status, "body": {"n": active}},
        "sql": [{"sql": "SELECT active FROM flags", "args": []}],
        "params": {"sort": "asc"},
        "search": {"query": {"sort": [{"id": "asc"}]}},
        "redis": {"ttl": 60},
        "assembly": {"n": active},
        "links": {"n": "flags.active"},
    }
    return Sample({"method": "GET", "path": "/flags"}, raw, db, db)


def record(*trials, base=None):
    base = base or get()
    return with_sources(base, deepcopy(base), [(s, deepcopy(s)) for s in trials])


class Trials(unittest.TestCase):
    def test_every_observed_layer_in_changed_fixture(self):
        for field in ("redis", "search", "params", "assembly", "links"):
            with self.subTest(field=field):
                trial = get(1)
                trial.raw[field] = {"changed": True}
                row = compare_case(record(get(1)), record(trial))
                self.assertEqual(row["result"], "different")
                self.assertEqual(row["layers"]["http"]["result"], "match")
                paths = row["layers"]["sources"]["paths"]
                self.assertTrue(any(f"/{field}/" in p for p in paths))

    def test_missing_trial_layer_is_not_a_difference(self):
        trial = get(1)
        del trial.raw["search"]
        self.assertEqual(
            compare_case(record(get(1)), record(trial))["result"], "unknown"
        )

    def test_incomplete_trial_does_not_hide_a_status_or_body_change(self):
        for status in (404, 500):
            with self.subTest(status=status):
                row = compare_case(
                    record(get(1)), record(get(0), base=get(status=status))
                )
                self.assertEqual(row["result"], "different")
                self.assertIn("/status", row["layers"]["http"]["paths"])
        base = get()
        base.raw["http"]["body"] = {"n": 2}
        for right in (
            record(get(2), base=base),
            base.record(),
            record(get(), base=base),
        ):
            row = compare_case(record(get(1)), right)
            self.assertEqual(row["result"], "different")
            self.assertEqual(row["layers"]["sources"]["result"], "unknown")

    def test_a_later_valid_trial_still_counts(self):
        last = get(2)
        last.raw["redis"]["ttl"] = 30
        row = compare_case(record(get(1), get(2)), record(get(), last))
        self.assertEqual(row["result"], "different")
        self.assertIn("reasons", row["layers"]["sources"])

    def test_missing_variant_and_incompatible_starting_data(self):
        baseline = record(get(1))
        for other in (
            get().record(),
            record(get()),
            record(get(2)),
            record(get(1), base=get(3)),
        ):
            self.assertEqual(compare_case(baseline, other)["result"], "unknown")

    def test_unobserved_required_path_is_unknown(self):
        sample = get()
        trial = get(1)
        r = with_sources(
            sample, sample, [(trial, trial)], required_paths=["/body/total"]
        )
        self.assertEqual(compare_case(r, r)["result"], "unknown")
        r = with_sources(sample, sample, [(trial, trial)], required_paths=["/body/n"])
        self.assertEqual(compare_case(r, r)["result"], "match")

    def test_incomplete_service_does_not_mask_a_trial_status(self):
        for status in (404, 500):
            trial = get(1, status)
            trial.raw["issues"] = {"redis": "missing"}
            row = compare_case(record(get(1)), record(trial))
            self.assertEqual(row["result"], "different")
            self.assertTrue(
                any(
                    p.endswith("/http/status")
                    for p in row["layers"]["sources"]["paths"]
                )
            )
            self.assertIn("reasons", row["layers"]["sources"])

    def test_missing_service_in_both_trials_is_unknown(self):
        trial = get(1)
        del trial.raw["redis"]
        row = record(trial)
        self.assertEqual(compare_case(row, row)["result"], "unknown")

    def test_report_moves_beyond_response_fields(self):
        trial = get(1)
        trial.raw["search"]["query"]["sort"][0]["id"] = "desc"
        (observation,) = record(trial)["sources"].values()
        self.assertEqual(observation["influence"]["search"], ["/query/sort/0/id"])

    def test_incomplete_job_evidence_never_matches(self):
        row = get().record()
        for jobs in ({}, {"foreground": {}, "events": [{}]}):
            row["jobs"] = jobs
            self.assertEqual(compare_case(row, row)["result"], "unknown")

    def test_input_changes_are_measured_in_each_application(self):
        from equivalence.flows import flows

        base = get()
        changed = get()
        changed.request["path"] += "?order=desc"
        changed.raw["search"]["query"]["sort"][0]["id"] = "desc"
        changed.raw["sql"][0]["sql"] += " ORDER BY id DESC"
        rows = {"base": base.record(), "query": changed.record()}
        report = flows(rows, rows, baseline="base")
        row = report["observations"][1]
        self.assertEqual(row["result"], "match")
        self.assertEqual(
            row["variation"]["left"]["paths"],
            ["/request/path", "/search/query/sort/0/id", "/mysql/statements/0"],
        )
        rows["query"] = get(1).record()
        report = flows(rows, rows, baseline="base")
        self.assertIn("reason", report["observations"][1]["variation"]["right"])
