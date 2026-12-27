"""Evaluate a flow report against independent, per-layer labels."""

from collections import Counter, defaultdict

from .flow_fields import ALL_LAYERS
from .model import require


def _rate(numerator, denominator):
    return {
        "numerator": numerator,
        "denominator": denominator,
        "value": numerator / denominator if denominator else None,
    }


def _summary(counts):
    tp, fp = counts["different", "different"], counts["match", "different"]
    fn, tn = counts["different", "match"], counts["match", "match"]
    positive = counts["different", "unknown"]
    negative = counts["match", "unknown"]
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "unknown_positive": positive,
        "unknown_negative": negative,
        "precision": _rate(tp, tp + fp),
        "recall": _rate(tp, tp + fn + positive),
        "false_positive_rate": _rate(fp, fp + tn),
        "unknown_rate": _rate(positive + negative, counts.total()),
    }


def accuracy(report, expected):
    """Score every labeled (case, layer) once, treating differences as positives.

    Each observed case needs at least one label. A missing case or layer is
    unknown and still counts against recall when a difference was expected.
    """
    require(isinstance(expected, dict) and expected, "expected labeled cases")
    for case, labels in expected.items():
        require(
            isinstance(case, str)
            and case
            and isinstance(labels, dict)
            and labels
            and all(
                name in ALL_LAYERS and label in ("match", "different")
                for name, label in labels.items()
            ),
            "expected layer labels of match or different for each case",
        )
    observed = {row["case"]: row["layers"] for row in report["observations"]}
    require(observed.keys() <= expected.keys(), "unlabeled case in flow report")

    layers = defaultdict(Counter)
    overall = Counter()
    mistakes = []
    for case in sorted(expected):
        for name, label in sorted(expected[case].items()):
            layer = observed.get(case, {}).get(name)
            actual = "unknown" if layer is None else layer["result"]
            layers[name][label, actual] += 1
            overall[label, actual] += 1
            if label != actual:
                mistakes.append(
                    {"case": case, "layer": name, "expected": label, "actual": actual}
                )
    return {
        "overall": _summary(overall),
        "layers": {name: _summary(counts) for name, counts in layers.items()},
        "mistakes": mistakes,
    }
