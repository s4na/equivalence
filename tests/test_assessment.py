"""Review practical migrations without hiding gaps or SQL differences."""

import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from equivalence.cli import main, report_html
from equivalence.flows import compare_case, flows
from equivalence.recording import Sample, with_sources


def read(count=1):
    db = {"bins": {"[1]": {"id": 1, "count": count}}}
    raw = {
        "http": {"status": 200, "body": {"count": count}},
        "sql": [{"sql": "SELECT count FROM bins WHERE id=1", "args": []}],
    }
    return Sample({"method": "GET", "path": "/bins/1"}, raw, db, db)


def project(request, raw):
    # Project service calls into domain values, without any recorder metadata.
    return {
        "request": request,
        "http": raw["http"],
        "mysql": {"lookup": "bin"},
        "redis": {"cache": "hit"},
        "search": {},
        "params": {},
        "links": {},
        "assembly": {},
        "issues": {},
    }


def ordered(count=1):
    sample = read(count)
    sample.raw["redis"] = {"calls": [{"command": "GET", "result": "cached"}]}
    sample.raw["timeline"] = {"events": ["mysql", "redis"]}
    return sample


class AssessmentTests(unittest.TestCase):
    def test_adapter_preserves_order_without_replacing_the_projection(self):
        sample = ordered()
        a = sample.record(project)
        self.assertEqual(a["mysql"], {"lookup": "bin"})
        self.assertEqual(a["redis"], {"cache": "hit"})
        self.assertEqual(compare_case(a, a, required=["timeline"])["result"], "match")
        other = ordered()
        other.raw["timeline"]["events"].reverse()
        b = other.record(project)
        pair = ({"case": a}, {"case": b})
        report = flows(*pair)
        self.assertEqual(report["counts"], {"different": 1})
        self.assertEqual(report["layer_counts"]["timeline"], {"different": 1})
        html = report_html(report, pair)
        self.assertIn("mysql[0] SELECT", html)
        self.assertIn("redis[0] GET", html)
        sample.raw["sql"].append({"sql": "SELECT id FROM bins", "args": []})
        broken = sample.record(project)
        self.assertEqual(compare_case(broken, broken)["result"], "unknown")

    def test_adapter_keeps_timeline_evidence_in_source_trials(self):
        def record(trial):
            return with_sources(ordered(), ordered(), [(trial, trial)], adapter=project)

        a = record(ordered(2))
        self.assertEqual(compare_case(a, a)["result"], "match")
        changed = ordered(2)
        changed.raw["timeline"]["events"].reverse()
        row = compare_case(a, record(changed))
        self.assertEqual(row["layers"]["sources"]["result"], "different")

    def test_read_strategy_is_reported_without_certifying_equivalence(self):
        a = read().record()
        b = deepcopy(a)
        b["mysql"]["statements"].append("SELECT id FROM bins")
        row = compare_case(a, b)
        self.assertEqual(row["result"], "different")
        self.assertEqual(row["impact"], "implementation")
        b["http"]["body"]["count"] = 0
        self.assertEqual(compare_case(a, b)["impact"], "behavior")

    def test_missing_on_both_sides_is_visible_and_can_be_required(self):
        a = read().record()
        pair = {"first": a}
        row = flows(pair, pair)["observations"][0]
        self.assertEqual(row["result"], "match")
        self.assertIn("redis", row["not_recorded"])
        row = compare_case(a, a, required=["redis", "timeline"])
        self.assertEqual(row["result"], "unknown")
        self.assertEqual(row["impact"], "unknown")
        self.assertEqual(row["layers"]["redis"]["result"], "unknown")
        b = deepcopy(a)
        b["http"]["status"] = 404
        row = compare_case(a, b, required=["redis"])
        self.assertEqual((row["result"], row["impact"]), ("different", "behavior"))
        self.assertEqual(row["gaps"], ["redis"])

    def test_incomplete_timeline_never_proves_a_match(self):
        a = read().record()
        a["redis"] = {"calls": [{"command": "GET"}]}
        a["timeline"] = {"events": ["mysql", "redis"]}
        self.assertEqual(compare_case(a, a)["result"], "match")
        b = deepcopy(a)
        b["timeline"]["events"].reverse()
        self.assertEqual(compare_case(a, b)["impact"], "behavior")
        pair = ({"case": a}, {"case": b})
        html = report_html(flows(*pair), pair)
        self.assertIn("mysql[0] SELECT", html)
        self.assertIn("redis[0] GET", html)
        for events in ([], ["mysql"], ["mysql", "redis", "redis"], [None]):
            b["timeline"]["events"] = events
            self.assertEqual(compare_case(a, b)["result"], "unknown")

    def test_a_different_commit_order_or_noop_write_is_not_a_read_refactor(self):
        a = read().record()
        a["mysql"]["statements"] = ["UPDATE bins SET count=1 WHERE id=1"]
        a["order"]["events"] = [{"kind": "update", "tables": ["bins"]}]
        b = deepcopy(a)
        b["mysql"]["statements"] = ["UPDATE bins SET count=1 WHERE id=2"]
        self.assertEqual(compare_case(a, b)["impact"], "behavior")

    def test_source_only_behavior_and_missing_evidence_do_not_cancel(self):
        a = read(2)
        b = deepcopy(a)
        b.raw["http"]["body"]["count"] = 1
        left = with_sources(read(), read(), [(a, a)])
        right = with_sources(read(), read(), [(b, b)])
        row = compare_case(left, right, required=["redis"])
        self.assertEqual(row["impact"], "behavior")
        self.assertIn("redis", row["gaps"])

    def test_cli_requirements_and_independent_labels(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pair = root / "pair"
            pair.write_text(json.dumps({"case": read().record()}))
            expected = root / "labels"
            expected.write_text(
                json.dumps({"case": {"http": "match", "redis": "different"}})
            )
            page = root / "index.html"
            report = root / "comparison.json"
            args = ["flows", "--left", str(pair), "--right", str(pair)]
            self.assertEqual(main([*args, "--require-layer", "redis"]), 2)
            self.assertEqual(
                main(
                    [
                        *args,
                        "--expected",
                        str(expected),
                        "--json",
                        str(report),
                        "--html",
                        str(page),
                    ]
                ),
                2,
            )
            data = json.loads(report.read_text())
            self.assertEqual(data["accuracy"]["overall"]["unknown_positive"], 1)
            self.assertEqual(data["counts"], {"unknown": 1})
            self.assertIn("Recall", page.read_text())
            self.assertIn("Not recorded", page.read_text())

    def test_specific_requirements_cover_entirely_missing_cases_and_empty_services(
        self,
    ):
        a = read().record()
        a["redis"] = {"calls": []}
        cases = {"warm": a, "cold": read().record()}
        report = flows(
            cases, cases, requirements={"warm": ["redis"], "missing": ["search"]}
        )
        self.assertEqual(report["counts"], {"unknown": 2, "match": 1})
        self.assertEqual(report["layer_counts"]["search"], {"unknown": 1})
        self.assertEqual(report["layer_counts"]["redis"], {"unknown": 1})

    def test_worker_order_difference_does_not_disappear_in_a_foreground_match(self):
        a = read().record()
        a["redis"] = {"calls": []}
        a["timeline"] = {"events": ["mysql"]}
        job = {
            "parent": None,
            "kind": "expire",
            "args": [],
            "attempts": 1,
            "status": "completed",
            "state": {},
            "mysql": {
                "statements": ["BEGIN", "COMMIT"],
                "effects": [{"kind": "begin"}, {"kind": "commit"}],
            },
            "redis": {"calls": [{"command": "DEL"}]},
            "timeline": {"events": ["mysql", "mysql", "redis"]},
        }
        a["jobs"] = {"foreground": {}, "events": [job]}
        b = deepcopy(a)
        self.assertEqual(
            compare_case(a, b, required=["redis", "timeline"])["result"], "match"
        )
        job["timeline"]["events"] = ["mysql", "redis", "mysql"]
        row = compare_case(a, b)
        self.assertEqual(row["layers"]["jobs"]["result"], "different")
        self.assertEqual(row["impact"], "behavior")
        del job["timeline"]
        self.assertEqual(compare_case(a, b)["result"], "unknown")
