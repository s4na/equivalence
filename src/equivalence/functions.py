"""Compare a bounded set of standalone integer functions without running either file."""

from collections import Counter

import z3

from .function_source import read_functions
from .function_terms import lower_function
from .model import Unsupported, require, span
from .proof import compare_exits, different_terms


def _check(name, sources, ranges, bits):
    try:
        exits = []
        for ruby, functions in sources:
            require(name in functions, "missing function")
            exits.append(lower_function(functions[name], ruby, bits))
        return compare_exits(*exits, ranges, different_terms)
    except Unsupported as exc:
        return {"result": "unknown", "reason": str(exc)}
    except (RecursionError, z3.Z3Exception):
        return {"result": "unknown", "reason": "translation or solver limit"}


def compare_functions(left, right, functions=(), *, input_bits=64):
    """Compare same-named definitions over a signed 32- or 64-bit input range."""
    require(
        type(input_bits) is int and input_bits in (32, 64),
        "expected a 32- or 64-bit input",
    )
    require(
        isinstance(functions, (list, tuple))
        and len(functions) <= 64
        and all(isinstance(name, str) and name for name in functions),
        "expected a list of at most 64 function names",
    )
    ranges = {"argument": list(span(input_bits))}
    report = {
        "version": 1,
        "scope": "Standalone functions only. Go int uses 64 bits. Ruby integers do not wrap.",
        "inputs": ranges,
        "functions": [],
        "result": "unknown",
    }
    try:
        sources = [read_functions(left), read_functions(right)]
    except Unsupported as exc:
        return {**report, "reason": str(exc)}
    except (OSError, ValueError, RecursionError):
        return {**report, "reason": "unreadable source file"}
    names = sorted(set(functions) or sources[0][1].keys() | sources[1][1].keys())
    rows = [
        {"function": name, **_check(name, sources, ranges, input_bits)}
        for name in names
    ]
    counts = Counter(row["result"] for row in rows)
    result = (
        "different"
        if counts["different"]
        else "unknown"
        if counts["unknown"]
        else "equivalent"
    )
    return {**report, "functions": rows, "counts": dict(counts), "result": result}
