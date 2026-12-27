"""Test route attribution and independent assertions using synthetic recordings."""

import unittest
from copy import deepcopy

from equivalence.model import Unsupported
from equivalence.shifter_cases import case_coverage


def route(path="/bins/:id", method="GET", **options):
    return {"method": method, "path": path, **options}


def bundle(path="/bins/7", method="GET", status=200):
    record = {
        "profile": "http+state",
        "scope": {"bins": ["size"]},
        "initial": "a" * 64,
        "state": {},
        "request": {"method": method, "path": path},
        "http": {"status": status, "body": {"size": 1}},
    }
    return {
        "source": {"one": record},
        "generated": {"one": deepcopy(record)},
        "contracts": {"one": deepcopy(record["http"])},
    }


class ShifterCases(unittest.TestCase):
    def check(self, routes, data, untested, *, failed=0, unassigned=0):
        self.assertEqual(
            case_coverage(routes, data),
            {
                "untested": untested,
                "failed_cases": failed,
                "unassigned_cases": unassigned,
            },
        )

    def test_only_an_observed_route_leaves_the_list(self):
        routes = [route("/"), route(), route(method="PUT")]
        self.check(routes, None, [1, 2, 3])
        self.check(routes, {key: {} for key in bundle()}, [1, 2, 3])
        self.check(routes, bundle(), [1, 3])
        self.check(routes, bundle("/"), [2, 3])

    def test_case_names_do_not_identify_a_route_or_supply_a_missing_peer(self):
        for side in ("source", "generated", "contracts"):
            with self.subTest(side=side):
                data = bundle()
                data[side].clear()
                self.check(
                    [route()],
                    data,
                    [1],
                    failed=1,
                    unassigned=0 if side == "contracts" else 1,
                )

    def test_same_method_and_path_but_different_requests_or_initial_rows(self):
        for change in (
            {"initial": "b" * 64},
            {"issues": {"http": "private"}},
            {"state": None},
        ):
            with self.subTest(change=change):
                data = bundle()
                data["generated"]["one"].update(change)
                self.check([route()], data, [1], failed=1)
        data = bundle()
        data["generated"]["one"]["request"]["body"] = None
        self.check([route()], data, [1], failed=1)

    def test_methods_and_paths_must_agree_on_both_sides(self):
        for change in ({"method": "HEAD"}, {"path": "/bins/8"}):
            with self.subTest(change=change):
                data = bundle()
                data["generated"]["one"]["request"].update(change)
                self.check([route()], data, [1], failed=1, unassigned=1)
        self.check([route()], bundle(method="HEAD"), [1], unassigned=1)

    def test_matching_errors_and_redirects_do_not_exercise_success(self):
        for status in (100, 300, 301, 404, 422, 500, 501, 503):
            with self.subTest(status=status):
                self.check(
                    [route()],
                    bundle(status=status),
                    [1],
                    failed=int(status in (100, 301, 500, 501, 503)),
                )
        self.check([route()], bundle(status=201), [])

    def test_redirect_requires_one_expected_location(self):
        for status in (301, 302, 303, 307, 308):
            with self.subTest(status=status):
                data = bundle(status=status)
                for side in ("source", "generated"):
                    data[side]["one"]["http"]["headers"] = {"LOCATION": ["/next"]}
                self.check([route()], data, [1], failed=1)
                data["contracts"]["one"]["headers"] = {"Location": "/next"}
                self.check([route()], data, [1])
                data["contracts"]["one"]["headers"]["Location"] = "/wrong"
                self.check([route()], data, [1], failed=1)

    def test_shared_bad_redirect_cannot_hide_behind_a_success(self):
        for headers in (
            {},
            {"Location": ["/a", "/b"]},
            {"Location": ""},
            {"Location": " "},
            {"Location": "/bad\r\nvalue"},
        ):
            with self.subTest(headers=headers):
                data = bundle(status=303)
                for side in ("source", "generated"):
                    data[side]["one"]["http"]["headers"] = headers
                data["contracts"]["one"]["headers"] = headers
                for side, cases in bundle().items():
                    data[side]["ok"] = cases["one"]
                self.check([route()], data, [], failed=1)

    def test_both_responses_can_have_the_same_bug(self):
        for field, wrong in (("status", 201), ("body", {"size": True})):
            with self.subTest(field=field):
                data = bundle()
                data["contracts"]["one"][field] = wrong
                self.check([route()], data, [1], failed=1)
                del data["contracts"]["one"][field]
                self.check([route()], data, [1], failed=1)

    def test_a_null_body_is_distinct_from_no_body(self):
        data = bundle(status=204)
        data["contracts"]["one"]["body"] = None
        for side in ("source", "generated"):
            data[side]["one"]["http"]["body"] = None
        self.check([route()], data, [])
        del data["generated"]["one"]["http"]["body"]
        self.check([route()], data, [1], failed=1)

    def test_writes_need_an_explicit_independent_state_expectation(self):
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            with self.subTest(method=method):
                routes = [route(method=method)]
                data = bundle(method=method)
                self.check(routes, data, [1], failed=1)
                data["contracts"]["one"]["state"] = {}
                self.check(routes, data, [])
                delta = {"bins": {"7": {"before": None, "after": {"size": 1}}}}
                data["contracts"]["one"]["state"] = delta
                self.check(routes, data, [1], failed=1)
                for side in ("source", "generated"):
                    data[side]["one"]["state"] = delta
                self.check(routes, data, [])
                del data["source"]["one"]["state"]
                self.check(routes, data, [1], failed=1)

    def test_only_scoped_snapshots_supply_recordings(self):
        data = bundle()
        for side in ("source", "generated"):
            record = data[side]["one"]
            del record["scope"]
            record.update(
                profile="mysql", mysql={"statements": []}, order={"events": []}
            )
        self.check([route()], data, [1], failed=1)

    def test_read_that_writes_also_needs_an_expectation(self):
        delta = {"bins": {"7": {"before": None, "after": {"size": 1}}}}
        for method in ("GET", "HEAD", "OPTIONS"):
            data = bundle(method=method)
            for side in ("source", "generated"):
                data[side]["one"]["state"] = delta
            self.check([route(method=method)], data, [1], failed=1)
            data["contracts"]["one"]["state"] = delta
            self.check([route(method=method)], data, [])

    def test_a_pass_never_erases_other_failures(self):
        data = bundle()
        for side in data.values():
            side["two"] = deepcopy(side["one"])
            side["three"] = deepcopy(side["one"])
        data["generated"]["two"]["http"]["status"] = 501
        data["contracts"]["three"]["body"] = {}
        self.check([route()], data, [], failed=2)

    def test_cross_case_checks_still_apply(self):
        data = bundle()
        for side in data.values():
            side["two"] = deepcopy(side["one"])
        data["contracts"]["two"]["same_ids"] = [
            ["/one/http/body/size", "/two/http/body/size"]
        ]
        self.check([route()], data, [])
        for side in ("source", "generated"):
            data[side]["two"]["http"]["body"]["size"] = 2
        data["contracts"]["two"]["body"]["size"] = 2
        self.check([route()], data, [], failed=1)

    def test_no_precedence_guess_or_second_credit(self):
        for other in (route("/bins/7"), route("/bins/:key"), route("/*rest")):
            with self.subTest(other=other):
                self.check([route(), other], bundle(), [1, 2], unassigned=1)

    def test_rails_capture_prefix_number_and_optional_extension(self):
        item = route(
            "/bins/v:rev/:id",
            path_style="rails",
            digits=["id"],
            extensions=["json", "xml"],
        )
        for path in ("/bins/v1/7", "/bins/v1/07.json", "/bins/v2/7.xml"):
            with self.subTest(path=path):
                self.check([item], bundle(path), [])
        for path in ("/bins/1/7", "/bins/v/7", "/bins/v1/-7", "/bins/v1/7.txt"):
            with self.subTest(path=path):
                self.check([item], bundle(path), [1], unassigned=1)

    def test_dots_depend_on_the_declared_path_style(self):
        data = bundle("/bins/7.json")
        self.check([route(path_style="go")], data, [])
        self.check([route(path_style="rails", extension="json")], data, [])
        for item in (
            route(),
            route(path_style="rails-no-format"),
            route(path_style="rails", extension="xml"),
        ):
            with self.subTest(item=item):
                self.check([item], data, [1], unassigned=1)
        self.check([route(), route("/bins/7.json")], data, [1, 2], unassigned=1)
        self.check([route("/bins/7.json")], bundle("/bins/7xjson"), [1], unassigned=1)

    def test_tails_can_consume_segments_but_cannot_bypass_constraints(self):
        self.check([route("/bins/*rest")], bundle("/bins/a/b"), [])
        root = route("/*rest", path_style="go")
        self.check([root], bundle("/"), [1], unassigned=1)
        self.check([{**root, "empty_tail": True}], bundle("/"), [])
        item = route("/bins/*rest", path_style="rails", extension="json")
        self.check([item], bundle("/bins/a/b.json"), [])
        self.check([item], bundle("/bins/a/b.xml"), [1], unassigned=1)

    def test_unsafe_paths_are_never_decoded_or_normalized(self):
        for path in (
            "/bins/7%2F8",
            "/bins/%",
            "/bins/７",
            "/bins/7#fragment",
            "/bins/7?x",
            "/bins/../7",
            "/bins/./7",
            "/bins//7",
            "/bins/7/",
            "/" + "a" * 4096,
        ):
            with self.subTest(path=path):
                self.check([route("/*rest")], bundle(path), [1], unassigned=1)

    def test_unsupported_syntax_cannot_be_ignored_to_get_a_unique_match(self):
        for other in (
            route("/bins/:x/:x"),
            route("/bins/*rest/x"),
            route(path_style="future"),
            route("/bins(/:id)"),
            route(constraints={}),
            route(digits=["id"]),
            route(path_style="rails", extension=".*"),
            route(empty_tail=True),
        ):
            with self.subTest(other=other), self.assertRaises(Unsupported):
                case_coverage([route(), other], bundle())

    def test_errors_never_publish_private_case_labels(self):
        data = bundle()
        data["contracts"]["private"] = {"status": "private"}
        with self.assertRaises(Unsupported) as raised:
            case_coverage([route()], data)
        self.assertNotIn("private", str(raised.exception))

    def test_invalid_or_oversized_inputs(self):
        for data in ([], {}, dict(bundle(), extra={}), dict(bundle(), generated=[])):
            with self.subTest(data=data), self.assertRaises(Unsupported):
                case_coverage([route()], data)
        with self.assertRaises(Unsupported):
            case_coverage([route()] * 4097, None)
        with self.assertRaises(Unsupported):
            case_coverage(
                [route()], dict(bundle(), generated={str(i): {} for i in range(4096)})
            )
