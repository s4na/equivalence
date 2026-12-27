"""Compare IDs using only the observed fields of one implementation at a time."""

import json
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from equivalence.cli import main
from equivalence.flows import flows
from equivalence.model import Unsupported
from equivalence.snapshots import evidence


def sample(identifier):
    scope = {"bins": ["id"]}
    saved = {"bins": {"A/B": {"id": identifier}}}
    return {
        "save": {
            **evidence(scope, {"bins": {}}, saved),
            "request": {"method": "POST", "path": "/bins"},
            "http": {
                "status": 201,
                "body": {"id": identifier},
                "headers": {"content-type": ["application/json"]},
            },
        },
        "view": {
            **evidence(scope, saved, saved),
            "request": {"method": "GET", "path": "/bins", "query": {"id": identifier}},
            "http": {"status": 200, "body": [{"id": identifier}]},
        },
    }


RULES = {
    "save": {
        "status": 201,
        "headers": {"Content-Type": "application/json"},
        "same_ids": [
            [
                "/save/http/body/id",
                "/save/state/bins/A~1B/after/id",
                "/view/request/query/id",
                "/view/http/body/0/id",
            ]
        ],
    },
    "view": {"status": 200},
}


def result(left, right=None, rules=RULES):
    report = flows(left, left if right is None else right, contracts=rules)
    return report["observations"][0]["contract"]


class ContractIDs(unittest.TestCase):
    def test_each_side_uses_its_own_readings_without_changing_pair_comparison(self):
        left = sample(7)
        right = sample(8)
        self.assertEqual(result(left, right)["result"], "match")
        right["view"]["request"]["query"]["id"] = 7
        outcome = result(left, right)
        self.assertEqual(outcome["left"]["result"], "match")
        self.assertEqual(outcome["right"]["result"], "violation")
        self.assertEqual(
            outcome["right"]["checks"]["same_ids"]["paths"], ["/same_ids/0"]
        )
        right["view"]["request"]["query"]["id"] = 8
        right["view"]["http"]["body"][0]["id"] = "8"
        self.assertEqual(result(right)["result"], "violation")

    def test_gaps_cannot_hide_known_disagreement(self):
        cases = sample("private-id")
        cases["save"]["issues"] = {"state": "unreliable"}
        self.assertEqual(result(cases)["result"], "unknown")
        del cases["save"]["issues"], cases["view"]
        self.assertEqual(result(cases)["result"], "unknown")
        cases["save"]["state"]["bins"]["A/B"]["after"]["id"] = "wrong-id"
        outcome = result(cases)
        self.assertEqual(outcome["result"], "violation")
        self.assertEqual(
            outcome["left"]["checks"]["same_ids"]["missing"], ["/same_ids/0"]
        )
        for secret in ("private-id", "wrong-id", "A~1B"):
            self.assertNotIn(secret, json.dumps(outcome))

    def test_require_concrete_ids_and_valid_evidence(self):
        for invalid in (None, " ", True, 1.0, [], {}):
            with self.subTest(invalid=invalid):
                self.assertEqual(result(sample(invalid))["result"], "violation")
        for patch in (
            {"initial": "bad"},
            {"state": {}},
            {"scope": {"bins": ["other"]}},
        ):
            cases = sample(1)
            cases["save"].update(patch)
            self.assertEqual(result(cases)["result"], "unknown")
        cases = sample(1)
        cases["view"]["http"]["body"] = []
        self.assertEqual(result(cases)["result"], "unknown")

    def test_reject_vacuous_or_invalid_groups(self):
        field = "/save/http/body/id"
        for invalid in (
            [],
            None,
            [field],
            [[field]],
            [[field, field]],
            [[field, "/other/http/body/id"]],
            [[field, "/view/http/status"]],
            [[field, "/view/state/table/key/invalid/id"]],
            [[field, "/view/request/~2"]],
            [["/view/http/body/id", "/view/request/id"]],
        ):
            rules = deepcopy(RULES)
            rules["save"]["same_ids"] = invalid
            with self.subTest(invalid=invalid), self.assertRaises(Unsupported):
                result(sample(1), rules=rules)

    def test_cli_detects_a_defect_shared_by_both_implementations(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        rules = root / "rules.json"
        rules.write_text(json.dumps(RULES))
        for check, code in (("good", 0), ("headers", 1), ("id", 1), ("missing", 2)):
            data = sample(4)
            if check == "headers":
                data["save"]["http"]["headers"] = {}
            elif check == "id":
                data["save"]["http"]["body"]["id"] = 5
            elif check == "missing":
                del data["save"]["http"]["headers"]
            cases = root / "cases.json"
            cases.write_text(json.dumps(data))
            output = root / f"{check}.json"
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
            ]
            self.assertEqual(main(list(map(str, args))), code)
            self.assertEqual(json.loads(output.read_text())["counts"], {"match": 2})
