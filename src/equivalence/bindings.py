"""Keep typed bind diagnostics separate from canonical SQL and effect comparisons."""

from decimal import Decimal
from hashlib import sha256
from math import isfinite


def _scalar(value):
    if value is None:
        return "nil"
    if type(value) is bool:
        return "b:true" if value else "b:false"
    if type(value) is int:
        return f"n:{value}"
    if (type(value) is float and isfinite(value)) or (
        type(value) is Decimal and value.is_finite()
    ):
        return f"d:{value}"
    if type(value) is str:
        return "s:" + sha256(value.encode()).hexdigest()
    raise ValueError("unsupported bind diagnostic")


def statement_bindings(statements):
    """Use wire positions from a successfully analyzed trace, including gaps."""
    rows = []
    for index, statement in enumerate(statements):
        args = statement["args"]
        if not args:
            continue
        try:
            driver = [_scalar(value) for value in args]
        except ValueError:
            continue
        row = {"statement": index, "driver": driver}
        before = statement.get("before")
        if isinstance(before, list) and len(before) == len(args):
            try:
                row["before"] = [_scalar(value) for value in before]
            except ValueError:
                # Unusable optional evidence does not invalidate driver values.
                pass
        rows.append(row)
    return rows
