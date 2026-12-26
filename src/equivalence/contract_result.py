"""Aggregate the results of independent contract checks."""


def aggregate(results: list[str]) -> str:
    """A violation survives missing evidence. Only a nonempty set of matches passes."""
    if not isinstance(results, list) or not results:
        return "unknown"
    if "violation" in results:
        return "violation"
    return "match" if all(value == "match" for value in results) else "unknown"
