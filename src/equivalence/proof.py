"""Compare bounded symbolic exits and recover a concrete input when they differ."""

import z3


def different_terms(left, right):
    if left.value.sort() != right.value.sort():
        return z3.BoolVal(True)
    return left.value != right.value


def compare_exits(left, right, ranges, different):
    """Require full coverage on both sides before comparing their guarded outputs."""
    solver = z3.Solver()
    solver.set(timeout=2500)
    for name, bounds in ranges.items():
        if bounds:
            if bounds[0] > bounds[1]:
                return {"result": "unknown", "reason": "empty shared domain"}
            solver.add(z3.Int(name) >= bounds[0], z3.Int(name) <= bounds[1])
    for exits in (left, right):
        # An absent exit would otherwise drop that input from the product.
        complete = z3.Or(*(guard for guard, _ in exits))
        if solver.check(z3.Not(complete)) != z3.unsat:
            return {"result": "unknown", "reason": "unverified response coverage"}
    solver.add(
        z3.Or(*[z3.And(a, b, different(x, y)) for a, x in left for b, y in right])
    )
    answer = solver.check()
    if answer == z3.unsat:
        return {"result": "equivalent"}
    if answer != z3.sat:
        return {"result": "unknown", "reason": "solver inconclusive"}
    model = solver.model()
    witness = {
        k: model.eval(z3.Int(k), model_completion=True).as_long() for k in ranges
    }
    return {"result": "different", "witness": witness}
