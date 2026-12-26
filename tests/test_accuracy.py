"""Score independent labels, including unobserved cases and layers."""

import json
import unittest

from equivalence.accuracy import accuracy
from equivalence.flows import flows
from equivalence.model import Unsupported


def capture(n):
    return {
        "profile": "mysql",
        "initial": "a" * 64,
        "request": {"method": "GET", "path": "/items"},
        "http": {"status": 200, "body": {"n": n}},
        "mysql": {"statements": []},
        "order": {"events": []},
        "state": {},
    }


class AccuracyTests(unittest.TestCase):
    def test_weight_each_labeled_case_and_layer_once(self):
        left = {key: capture(1) for key in ("a", "b", "c", "d")}
        right = {"a": capture(2), "b": capture(2), "c": capture(1)}
        labels = {
            "a": {"http": "different", "mysql": "match"},
            "b": {"http": "match"},
            "c": {"http": "different"},
            "d": {"http": "different"},
        }
        report = flows(left, right)
        score = accuracy(report, labels)
        self.assertEqual(json.loads(json.dumps(score, allow_nan=False)), score)
        self.assertEqual(
            score["overall"],
            {
                "tp": 1,
                "fp": 1,
                "tn": 1,
                "fn": 1,
                "unknown_positive": 1,
                "unknown_negative": 0,
                "precision": {"numerator": 1, "denominator": 2, "value": 0.5},
                "recall": {"numerator": 1, "denominator": 3, "value": 1 / 3},
                "false_positive_rate": {"numerator": 1, "denominator": 2, "value": 0.5},
                "unknown_rate": {"numerator": 1, "denominator": 5, "value": 0.2},
            },
        )
        self.assertEqual(set(score["layers"]), {"http", "mysql"})
        self.assertEqual(score["layers"]["mysql"]["tn"], 1)
        self.assertEqual(score["layers"]["http"]["unknown_rate"]["value"], 0.25)
        self.assertEqual(
            score["mistakes"],
            [
                {
                    "case": "b",
                    "layer": "http",
                    "expected": "match",
                    "actual": "different",
                },
                {
                    "case": "c",
                    "layer": "http",
                    "expected": "different",
                    "actual": "match",
                },
                {
                    "case": "d",
                    "layer": "http",
                    "expected": "different",
                    "actual": "unknown",
                },
            ],
        )

    def test_missing_case_and_missing_layer_are_unknown(self):
        data = {"a": capture(1)}
        report = flows(data, data)
        score = accuracy(report, {"a": {"redis": "match"}, "b": {"http": "different"}})
        overall = score["overall"]
        self.assertEqual(overall["unknown_negative"], 1)
        self.assertEqual(overall["unknown_positive"], 1)
        self.assertEqual(overall["unknown_rate"]["value"], 1)
        self.assertEqual(overall["recall"]["value"], 0)
        self.assertIsNone(overall["precision"]["value"])
        self.assertIsNone(overall["false_positive_rate"]["value"])
        self.assertIsNone(score["layers"]["redis"]["recall"]["value"])
        self.assertEqual([m["actual"] for m in score["mistakes"]], ["unknown"] * 2)

    def test_reject_invalid_or_incomplete_labels_without_echoing_input(self):
        data = {"example": capture(1)}
        report = flows(data, data)
        for labels in (
            None,
            {},
            [],
            {"example": []},
            {"example": {}},
            {"example": {"http": "unknown"}},
            {"example": {"example": "different"}},
            {"example": {"http": []}},
            {"other": {"http": "match"}},
        ):
            with self.subTest(labels=labels), self.assertRaises(Unsupported) as exc:
                accuracy(report, labels)
            self.assertNotIn("example", str(exc.exception))
