"""Check a single committed write transaction followed by one job publication."""

_EVENTS = frozenset({"begin", "write", "commit", "rollback", "publish"})


def verdict(events: list[str] | None, durable: bool | None) -> str:
    """Check complete ordered effects and an independently observed state change."""
    if (
        type(durable) is not bool
        or type(events) is not list
        or any(type(event) is not str or event not in _EVENTS for event in events)
    ):
        return "unknown"
    if (
        durable
        and len(events) >= 4
        and events[0] == "begin"
        and all(event == "write" for event in events[1:-2])
        and events[-2:] == ["commit", "publish"]
    ):
        return "match"
    return "violation"
