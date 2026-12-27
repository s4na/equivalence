"""Compare independent route inventories, generated bindings and test evidence."""

from collections import Counter
from pathlib import Path

from .inventory import scan_routes
from .inventory_patterns import route_pattern
from .model import Unsupported, require
from .observation_json import load_observations, read_json
from .shifter_cases import case_coverage
from .shifter_delivery import native_gaps
from .shifter_source import source_inventory

_SCOPE = (
    "Reproduced files, static route candidates and recorded HTTP cases only. "
    "Positions are one-based in routes.json. Unseen declarations, actual dispatch, "
    "test provenance and behavior outside these cases remain unverified."
)


def _observations(path):
    if path is None:
        return None
    path = Path(path)
    require(
        path.is_file() and not path.is_symlink(), "expected a regular observation file"
    )
    limit = 4 * 1024 * 1024
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    require(len(data) <= limit, "observation file too large")
    result = load_observations(data)
    require(isinstance(result, dict), "expected an observation bundle")
    return result


def _compare(keys, stats, expected, language):
    return {
        "absent": [i for i, key in enumerate(expected, 1) if key not in keys],
        "extra": len(keys.difference(expected)),
        "unresolved": stats["unsupported"] + stats["syntax_errors"],
        "duplicates": stats["duplicates"],
        "wrong_language": stats["language"] != language,
    }


def _inventory(scan, expected, language):
    try:
        return _compare(*scan(), expected, language)
    except Unsupported:
        # Do not lose the known implementation gaps on an opaque declaration.
        return {"unavailable": True}


def _part_issues(manifest):
    count = 0
    for part in manifest.get("parts", {}).values():
        value = part.get("issues") if isinstance(part, dict) else None
        require(type(value) is int and value >= 0, "missing component issue count")
        count += value
    return count


def audit(report, app, source, evidence, *, test_plan=None, manifest=None, table=None):
    """Run only after byte-for-byte reproduction and validation of the bindings."""
    report["scope"] = _SCOPE
    to_go = report["target"] == "to-go"
    generated = app / "shifted" if to_go else app
    router = read_json((generated / "routes.json").read_bytes())
    routes = router["routes"]
    expected = [route_pattern(r["method"], r["path"], "ruby")[0] for r in routes]
    counts = Counter(expected)
    tails = {
        r["method"]: (r["path"], r["target"]) for r in routes if r.get("empty_tail")
    }
    original = "rails" if to_go else "go"
    gaps = {
        "unimplemented": [
            i
            for i, r in enumerate(routes, 1)
            if r["target"].startswith("manual:") or r["target"] == "unsupported"
        ],
        "ambiguous": [i for i, key in enumerate(expected, 1) if counts[key] > 1],
        "component_issues": _part_issues(manifest) if manifest else 0,
        "source": {"unavailable": True}
        if table is not None
        else _inventory(
            lambda: source_inventory(
                source, original, production=router.get("production", False)
            ),
            expected,
            "ruby" if to_go else "go",
        ),
        "generated": _inventory(
            lambda: scan_routes(app, empty_tails=tails),
            expected,
            "go" if to_go else "ruby",
        ),
    }
    if manifest is None:
        gaps.update(native_gaps(source, app, routes, to_go=to_go))
        report["scope"] += " Includes source declaration and generated handler checks."
        if "schema" in gaps:
            report["scope"] += " Includes static schema checks, without running SQL."
    report["gaps"] = gaps
    if test_plan is not None:
        report["scope"] += (
            " Checks required requests and contracts from the supplied test plan."
        )
    gaps.update(
        case_coverage(routes, _observations(evidence), plan=_observations(test_plan))
    )
    if any(any(v.values()) if isinstance(v, dict) else v for v in gaps.values()):
        return "missing or inconclusive implementation or test evidence"
    return None
