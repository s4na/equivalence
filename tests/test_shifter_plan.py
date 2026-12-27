"""Independent cases must survive deletions and changes in both recordings."""

import unittest

from test_shifter_cases import bundle, route

from equivalence.model import Unsupported
from equivalence.shifter_cases import case_coverage


def planned_case(method="GET"):
    evidence = bundle(method=method)
    plan = evidence.pop("contracts")
    plan["one"]["request"] = {"method": method, "path": "/bins/7"}
    return evidence, plan


class ShifterPlan(unittest.TestCase):
    def test_count_each_missing_and_unplanned_label_once(self):
        evidence, plan = planned_case()
        plan["absent"] = plan["one"]
        for name, side in evidence.items():
            plan[name] = plan["one"]
            side[name] = side["one"]
            side["extra-" + name] = side["one"]
            side["extra-both"] = side["one"]
        self.assertEqual(
            case_coverage([route()], evidence, plan=plan),
            {
                "missing_cases": 3,
                "unplanned_cases": 3,
                "failed_cases": 6,
                "unassigned_cases": 5,
                "untested": [],
            },
        )

    def test_matching_runs_can_share_the_wrong_request_or_response(self):
        for field, value in (
            ("request", {"method": "GET", "path": "/bins/8"}),
            ("request", {"method": "GET", "path": "/bins/7", "body": None}),
            ("status", 201),
            ("body", {"size": 2}),
        ):
            with self.subTest(field=field, value=value):
                evidence, plan = planned_case()
                plan["one"][field] = value
                self.assertEqual(
                    case_coverage([route()], evidence, plan=plan),
                    {
                        "missing_cases": 0,
                        "unplanned_cases": 0,
                        "failed_cases": 1,
                        "unassigned_cases": 0,
                        "untested": [1],
                    },
                )

    def test_planned_writes_still_need_expected_state(self):
        evidence, plan = planned_case("PUT")
        routes = [route(method="PUT")]
        self.assertEqual(case_coverage(routes, evidence, plan=plan)["failed_cases"], 1)
        plan["one"]["state"] = {}
        self.assertEqual(case_coverage(routes, evidence, plan=plan)["untested"], [])

    def test_plan_requires_a_request_status_and_body_for_each_case(self):
        evidence, plan = planned_case()
        with self.assertRaises(Unsupported):
            case_coverage([route()], evidence, plan={})
        for field in ("request", "status", "body"):
            with self.subTest(field=field), self.assertRaises(Unsupported):
                partial = plan["one"].copy()
                del partial[field]
                case_coverage([route()], evidence, plan={**plan, "absent": partial})

    def test_cannot_embed_contracts_or_omit_a_recording(self):
        evidence, plan = planned_case()
        for invalid in (
            {**evidence, "contracts": plan},
            {"source": evidence["source"]},
            {"generated": evidence["generated"]},
        ):
            with self.subTest(keys=invalid.keys()), self.assertRaises(Unsupported):
                case_coverage([route()], invalid, plan=plan)
