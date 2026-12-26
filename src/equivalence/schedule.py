"""One cache slot, one cold or warm read and one committed version change."""

import z3


def orders(*, retry=False):
    """Enumerate all linearizations of the two actors' checkpoint sequences.

    A read includes sampling the DB on a miss. A fill is a no-op on a hit.
    Retry means the invalidator runs a second time, after its first deletion.
    """
    if type(retry) is not bool:
        raise ValueError("expected a boolean retry flag")
    names = ["read", "fill", "commit", "invalidate"]
    if retry:
        names.append("retry")
    index = {event: z3.Int(event) for event in names}
    solver = z3.Solver()
    solver.add(z3.Distinct(*index.values()))
    for position in index.values():
        solver.add(position >= 0, position < len(names))
    solver.add(index["read"] < index["fill"], index["commit"] < index["invalidate"])
    if retry:
        solver.add(index["invalidate"] < index["retry"])

    schedules = []
    while True:
        status = solver.check()
        if status == z3.unsat:
            return sorted(schedules)
        if status != z3.sat:
            raise RuntimeError("incomplete cache schedule enumeration")
        model = solver.model()
        schedules.append(sorted(names, key=lambda name: model[index[name]].as_long()))
        solver.add(z3.Or([p != model[p] for p in index.values()]))


def assess(events, *, warm, retry, before, after, cached):
    """Check the final Redis version against a replay of the observed order.

    Supply nonnegative DB versions from independent before/after reads.
    An observed empty slot is None. Missing evidence or a result unexplained
    by this protocol (e.g. external eviction) cannot certify the replay.
    """
    if (
        type(warm) is not bool
        or type(retry) is not bool
        or not isinstance(events, list)
        or not all(isinstance(e, str) for e in events)
        or any(type(v) is not int or v < 0 for v in (before, after))
        or before == after
        or (cached is not None and type(cached) is not int)
    ):
        return "unknown"
    writer = ["commit", "invalidate"] + (["retry"] if retry else [])
    if [e for e in events if e in writer] != writer or [
        e for e in events if e not in writer
    ] != ["read", "fill"]:
        return "unknown"

    version = before
    slot = before if warm else None
    pending = None
    for event in events:
        if event == "read":
            if slot is None:
                pending = version
        elif event == "commit":
            version = after
        elif event == "fill":
            if pending is not None:
                slot = pending
        else:
            slot = None
    if cached != slot:
        return "unknown"
    return "violation" if cached == before else "match"
