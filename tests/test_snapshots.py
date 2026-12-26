"""Independent HTTP and persisted state evidence for a small synthetic store."""

import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from equivalence.cli import main
from equivalence.flows import compare_case, flows
from equivalence.snapshots import evidence

SCOPE = {"bins": ["slot", "free"], "audit": ["id"]}
OLD = {"slot": 3, "free": True}
NEW = {"slot": 3, "free": False}
BEFORE = {"bins": {"[3]": OLD}, "audit": {}}
AFTER = {"bins": {"[3]": NEW}, "audit": {}}
CHANGE = {"bins": {"[3]": {"before": OLD, "after": NEW}}}


def capture():
    return {
        **evidence(SCOPE, BEFORE, AFTER),
        "request": {"method": "PUT", "path": "/bins/3", "body": {"free": False}},
        "http": {"status": 200, "body": {"free": False}},
    }


class SnapshotTests(unittest.TestCase):
    def test_complete_snapshots_include_empty_tables_and_unchanged_rows(self):
        after = deepcopy(AFTER)
        row = evidence(SCOPE, BEFORE, after)
        after["bins"].clear()
        self.assertEqual(row["profile"], "http+state")
        self.assertEqual(row["state"], CHANGE)
        self.assertEqual(row["initial"], evidence(SCOPE, BEFORE, BEFORE)["initial"])
        self.assertNotEqual(row["initial"], evidence(SCOPE, AFTER, AFTER)["initial"])
        for image in [
            {"bins": {}},
            {"bins": {"[3]": {"slot": 3}}, "audit": {}},
            {"bins": {"": OLD}, "audit": {}},
        ]:
            with self.subTest(image=image), self.assertRaises(ValueError):
                evidence(SCOPE, image, image)

    def test_cli_scores_the_two_layers_independently(self):
        left = {"one": capture(), "two": capture()}
        right = deepcopy(left)
        right["one"]["state"]["bins"]["[3]"]["after"]["free"] = 0
        right["two"]["http"]["body"] = {"free": 0}
        expected = {
            "one": {"state": "different", "http": "match"},
            "two": {"state": "match", "http": "different"},
        }
        with tempfile.TemporaryDirectory() as root:
            output = Path(root) / "report.json"
            args = ["flows", "--json", str(output)]
            for key, value in [
                ("left", left),
                ("right", right),
                ("expected", expected),
            ]:
                path = Path(root) / key
                path.write_text(json.dumps(value))
                args.extend(["--" + key, str(path)])
            self.assertEqual(main(args), 1)
            result = json.loads(output.read_text())
        self.assertEqual(result["accuracy"]["mistakes"], [])
        self.assertEqual(result["impact_counts"], {"behavior": 2})
        one, two = (row["layers"] for row in result["observations"])
        self.assertEqual(one["state"]["paths"], ["/bins/[3]/after/free"])
        self.assertEqual(two["http"]["paths"], ["/body/free"])

    def test_incompatible_evidence(self):
        a = capture()
        for invalid in [
            {"profile": "mysql"},
            {"projection": "adapter"},
            {"mysql": {"statements": []}},
            {"request": {"method": "GET"}},
            {"initial": "short"},
            {"selection": ""},
            {"scope": {}},
            {"scope": {"x": []}},
            {"scope": {"x": ["id", "id"]}},
            {"scope": {"x": [[]]}},
        ]:
            row = {**a, "state": {}, **invalid}
            with self.subTest(invalid=invalid):
                self.assertEqual(compare_case(row, row)["result"], "unknown")
        b = capture()
        b["scope"]["bins"].reverse()
        self.assertEqual(compare_case(a, b)["result"], "match")
        for other in [
            {**a, "profile": "mysql"},
            {**a, "initial": "c" * 64},
            {**a, "selection": "brief"},
            {**a, "scope": {"bins": ["slot", "free"]}},
        ]:
            self.assertEqual(compare_case(a, other)["result"], "unknown")
        b["state"]["bins"]["[3]"]["before"]["free"] = 1
        self.assertEqual(compare_case(a, b)["result"], "unknown")
        cases = {"a": a, "b": b}
        variation = flows(cases, cases, baseline="a")["observations"][1]["variation"]
        self.assertIn("reason", variation["left"])

    def test_response_headers_have_case_insensitive_names(self):
        a, b = capture(), capture()
        a["http"]["headers"] = {"X-Notice": "a"}
        b["http"]["headers"] = {"x-notice": ["a"]}
        self.assertEqual(compare_case(a, b)["result"], "match")
        del b["http"]["headers"]
        a["http"]["headers"] = {"X-Notice": ["a", "b"]}
        self.assertEqual(compare_case(a, b)["result"], "unknown")
        b["http"]["headers"] = {"x-notice": ["a", "b"]}
        self.assertEqual(compare_case(a, b)["result"], "match")
        b["http"]["headers"]["x-notice"].reverse()
        self.assertEqual(compare_case(a, b)["result"], "different")
        b["http"]["headers"]["X-Notice"] = "ambiguous"
        self.assertEqual(compare_case(a, b)["result"], "unknown")
        b["http"]["status"] = 422
        self.assertEqual(compare_case(a, b)["layers"]["http"]["paths"], ["/status"])
        del b["http"]["body"]
        self.assertEqual(compare_case(a, b)["layers"]["http"]["paths"], ["/status"])
        b["http"]["status"] = "422"
        self.assertEqual(compare_case(a, b)["result"], "unknown")

    def test_incomplete_state_cannot_hide_a_response_change(self):
        a = capture()
        for table, before, after in [
            ("bins", OLD, OLD),
            ("bins", {"slot": 3}, NEW),
            ("bins", OLD, {**NEW, "extra": None}),
            ("unseen", None, NEW),
            ("bins", None, None),
        ]:
            b = capture()
            b["state"] = {table: {"[3]": {"before": before, "after": after}}}
            self.assertEqual(compare_case(a, b)["result"], "unknown")
            b["http"]["status"] = 403
            row = compare_case(a, b)
            self.assertEqual(row["result"], "different")
            self.assertEqual(row["gaps"], ["state"])
        for layer in ("http", "state"):
            b = capture()
            del b[layer]
            self.assertEqual(compare_case(b, b)["result"], "unknown")
            b = {**a, "issues": {layer: "incomplete"}}
            self.assertEqual(compare_case(a, b)["result"], "unknown")
        self.assertEqual(compare_case(a, a, required=["mysql"])["result"], "unknown")

    def test_contract_checks_only_the_selected_observations(self):
        a = capture()

        def check(spec):
            side = {"one": a}
            row = flows(side, side, contracts={"one": spec})["observations"][0]
            return row["contract"]["left"]["result"]

        self.assertEqual(
            check({**a["http"], "request": a["request"], "state": CHANGE}), "match"
        )
        self.assertEqual(check({"state": {}}), "violation")
        self.assertEqual(check({"no_writes": True}), "violation")
        a["state"] = {}
        self.assertEqual(check({"state": {}}), "match")
        self.assertEqual(check({"state": {"absent": CHANGE["bins"]}}), "unknown")
        self.assertEqual(check({"no_writes": True}), "unknown")
        self.assertEqual(check({"jobs": []}), "unknown")
        self.assertEqual(check({"publish_after_commit": "deliver"}), "unknown")
