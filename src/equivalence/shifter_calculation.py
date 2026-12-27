"""Check a Go JSON calculation's field order and postfix programs without running them."""

import re

from .model import require


def _steps(tokens):
    require(
        isinstance(tokens, list) and 1 <= len(tokens) <= 63,
        "invalid calculation length",
    )
    depth = 0
    for index, token in enumerate(tokens):
        require(isinstance(token, str), "invalid calculation token")
        if token == "x":
            depth += 1
        elif token in ("+", "-", "*", "==", "!=", "<", ">", "<=", ">="):
            require(depth >= 2, "missing calculation operand")
            require(
                token in ("+", "-", "*") or index == len(tokens) - 1,
                "comparison must end the calculation",
            )
            depth -= 1
        else:
            require(
                re.fullmatch(r"0|-?[1-9][0-9]{0,18}", token)
                and -(2**63) <= int(token) < 2**63,
                "invalid calculation integer",
            )
            depth += 1
    require(depth == 1 and "x" in tokens, "expected one result using the path value")


def validate_calculation(fields):
    """Shifter emits one program for each JSON key in ascending ASCII order."""
    require(
        isinstance(fields, list) and 1 <= len(fields) <= 32,
        "invalid calculation field count",
    )
    previous = ""
    for field in fields:
        require(
            isinstance(field, dict)
            and set(field) == {"name", "steps"}
            and isinstance(field["name"], str)
            and re.fullmatch(r"[A-Za-z0-9_.-]+", field["name"])
            and previous < field["name"],
            "invalid, duplicate or unordered calculation field",
        )
        _steps(field["steps"])
        previous = field["name"]
