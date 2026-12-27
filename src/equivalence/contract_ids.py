"""Check ID continuity across recorded operations on one implementation."""

from .model import require
from .observation_fields import MISSING, lookup, tokens


def compile_groups(owner, groups, contracts):
    """Resolve the contract's pointers once, without reading either recording."""
    require(isinstance(groups, list) and groups, "expected ID groups")
    result = []
    for group in groups:
        require(isinstance(group, list) and len(group) >= 2, "expected ID fields")
        paths = [tokens(pointer) for pointer in group]
        require(
            len(set(paths)) == len(paths) and any(path[0] == owner for path in paths),
            "expected distinct ID fields including this case",
        )
        for path in paths:
            require(
                len(path) >= 3
                and path[0] in contracts
                and isinstance(contracts[path[0]], dict)
                and "batch" not in contracts[path[0]]
                and (
                    path[1] == "request"
                    or path[1:3] == ("http", "body")
                    or (
                        path[1] == "state"
                        and len(path) >= 6
                        and path[4] in ("before", "after")
                    )
                ),
                "expected a request, response body or row field in a named request case",
            )
        result.append(paths)
    return result


def check(groups, captures):
    """A missing ID cannot excuse two observed IDs that disagree."""
    conflicts, missing = [], []
    for index, group in enumerate(groups):
        location = f"/same_ids/{index}"
        values = set()
        gap = invalid = False
        for case, layer, *path in group:
            record, valid = captures[case]
            value = MISSING
            if "request" in valid and layer in valid:
                value = lookup(record[layer], path)
            if value is MISSING:
                gap = True
            elif type(value) is int or isinstance(value, str) and value.strip():
                values.add(value)
            else:
                invalid = True
        if invalid or len(values) > 1:
            conflicts.append(location)
        if gap:
            missing.append(location)
    return {
        "result": "violation" if conflicts else "unknown" if missing else "match",
        "paths": conflicts,
        "missing": missing,
    }
