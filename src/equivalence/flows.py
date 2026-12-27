"""Aggregate case comparisons and independent contract checks into flow reports."""

from collections import Counter

from . import contracts as acceptance
from .flow_comparison import compare_case, variation
from .flow_contracts import assess_contract, publication
from .flow_fields import (
    ALL_LAYERS,
    EVIDENCE,
    LAYERS,
    call_labels,
    changes,
    timeline_calls,
)
from .flow_layers import compare_layer
from .model import require

__all__ = [
    "ALL_LAYERS",
    "EVIDENCE",
    "LAYERS",
    "call_labels",
    "changes",
    "compare_case",
    "compare_layer",
    "flows",
    "timeline_calls",
]


def flows(
    left,
    right,
    *,
    baseline=None,
    required=(),
    requirements=None,
    publish_after_commit=None,
    contracts=None,
):
    """Compare the cases and report independent contract and publication checks."""
    if contracts is not None:
        acceptance.validate(contracts)
        require(publish_after_commit is None, "select one source of publication checks")
    require(
        isinstance(left, dict)
        and isinstance(right, dict)
        and (left or right or requirements or contracts),
        "expected non-empty flow observations",
    )
    if baseline is not None:
        require(
            all(isinstance(side.get(baseline), dict) for side in (left, right)),
            "expected the named baseline on both sides",
        )
    if requirements is None:
        requirements = {}
    require(
        isinstance(requirements, dict)
        and all(
            isinstance(case, str)
            and case
            and isinstance(names, list)
            and names
            and all(name in ALL_LAYERS for name in names)
            for case, names in requirements.items()
        ),
        "expected nonempty per-case layer lists",
    )
    rows = []
    counts = {}
    for case in sorted(
        left.keys() | right.keys() | requirements.keys() | (contracts or {}).keys()
    ):
        needed = [*required, *requirements.get(case, ())]
        a, b = left.get(case, {}), right.get(case, {})
        row = compare_case(a, b, required=needed)
        if contracts is not None:
            row["contract"] = assess_contract(a, b, contracts.get(case))
        if publish_after_commit is not None:
            require(
                isinstance(publish_after_commit, str) and publish_after_commit.strip(),
                "expected a job kind or @request",
            )
            row["publication"] = {"target": publish_after_commit}
            for side, capture in (("left", a), ("right", b)):
                row["publication"][side] = publication(capture, publish_after_commit)
        if baseline is not None and case != baseline:
            row["variation"] = {
                "baseline": baseline,
                "left": variation(left[baseline], left.get(case)),
                "right": variation(right[baseline], right.get(case)),
            }
        rows.append({"case": case, **row})
        for name in row["layers"] or row["gaps"]:
            counts.setdefault(name, Counter())[
                row["layers"][name]["result"] if row["layers"] else "unknown"
            ] += 1
    return {
        "version": 1,
        "scope": "Observed requests and batches only. Paths are JSON pointers within each layer.",
        "observations": rows,
        **(
            {"contract_counts": Counter(row["contract"]["result"] for row in rows)}
            if contracts is not None
            else {}
        ),
        "impact_counts": Counter(row["impact"] for row in rows),
        "unrecorded_counts": Counter(
            name for row in rows for name in row["not_recorded"]
        ),
        "layer_counts": counts,
        "counts": Counter(row["result"] for row in rows),
    }
