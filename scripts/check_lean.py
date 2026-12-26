"""Cross-check the implementation against the Lean proofs."""

import subprocess
import sys
from collections import Counter
from dataclasses import dataclass
from itertools import product
from pathlib import Path

import z3

ROOT = Path(__file__).resolve().parents[1]
# Always check this checkout, even with an older wheel in the environment.
sys.path.insert(0, str(ROOT / "src"))
from equivalence.accuracy import _summary
from equivalence.batch_crash import valid_cut
from equivalence.batch_recovery import once
from equivalence.contract_result import aggregate
from equivalence.delivery import classify
from equivalence.dispatch import resolved
from equivalence.model import Term, binary
from equivalence.publication import verdict
from equivalence.races import controls
from equivalence.schedule import assess, orders

RESULT = z3.Int("unbounded_result")
X, Y = z3.Ints("x y")
P, Q = z3.Bools("p q")
OPERATORS = {
    z3.Z3_OP_ADD: "+",
    z3.Z3_OP_SUB: "-",
    z3.Z3_OP_MUL: "*",
    z3.Z3_OP_MOD: "%",
    z3.Z3_OP_IDIV: "/",
    z3.Z3_OP_LT: "<",
    z3.Z3_OP_GT: ">",
    z3.Z3_OP_LE: "≤",
    z3.Z3_OP_GE: "≥",
    z3.Z3_OP_EQ: "=",
    z3.Z3_OP_DISTINCT: "≠",
    z3.Z3_OP_AND: "∧",
    z3.Z3_OP_OR: "∨",
}


def lean_term(expr):
    """Use Lean Int and Prop. Only accept the fragment used by the model."""
    if expr.eq(RESULT):
        return "n"
    if any(expr.eq(v) for v in (X, Y, P, Q)):
        return str(expr)
    if z3.is_int_value(expr):
        return f"({expr.as_long()})"
    if z3.is_true(expr) or z3.is_false(expr):
        return str(expr)
    kind = expr.decl().kind()
    if kind == z3.Z3_OP_UMINUS:
        return f"(-{lean_term(expr.arg(0))})"
    if kind == z3.Z3_OP_ITE:
        cond, yes, no = map(lean_term, expr.children())
        return f"(if {cond} then {yes} else {no})"
    op = OPERATORS.get(kind)
    if op is None or expr.num_args() != 2:
        raise ValueError(f"unsupported expression: {expr}")
    left, right = expr.children()
    if op in ("/", "%") and not (z3.is_int_value(right) and right.as_long() > 0):
        raise ValueError("expected a positive, constant divisor")
    if z3.is_bool(left) and op == "=":
        op = "↔"
    return f"({lean_term(left)} {op} {lean_term(right)})"


def operation_cases():
    # Operands stay symbolic. The right sides are independent of the Z3
    # operator table, so a changed translation must still meet its contract.
    x, y = Term(X, (-128, 127)), Term(Y, (-128, 127))
    for op in ("+", "-", "*", "<", "<=", ">", ">=", "==", "!="):
        actual = lean_term(binary(op, x, y).value)
        expected = {"<=": "≤", ">=": "≥", "==": "=", "!=": "≠"}.get(op, op)
        relation = "=" if op in ("+", "-", "*") else "↔"
        yield f"example (x y : Int) : {actual} {relation} (x {expected} y) := by rfl"
    for op, expected in (("&&", "∧"), ("||", "∨")):
        actual = lean_term(binary(op, Term(P), Term(Q)).value)
        yield f"example (p q : Prop) : {actual} ↔ (p {expected} q) := by rfl"


def division_cases():
    # The model requires a concrete divisor. Instantiate the general Lean
    # theorems for both signs, including the Go overflow divisor of -1.
    x = Term(X, (-128, 127))
    for lang, prefix in (("ruby", "f"), ("go", "t")):
        for d in (1, -1, 3, -3):
            proof = f"{lang}_{'pos' if d > 0 else 'neg'} x {abs(d)}"
            if lang == "ruby":
                proof += " (by decide)"
            for op, suffix in (("/", "div"), ("%", "mod")):
                term = binary(op, x, Term.number(d), ruby=lang == "ruby")
                expected = f"Int.{prefix}{suffix} x ({d})"
                lemma = proof if op == "/" else f"{lang}_rem ({proof})"
                yield f"example (x : Int) : {lean_term(term.value)} = {expected} := {lemma}"


def wrapping_cases():
    for width in (8, 16, 32, 64):
        half = 1 << (width - 1)
        bounds = (-half, half - 1)
        x = Term(X, bounds)
        # Each pair triggers a potentially overflowing arithmetic translation.
        for op, constant in (("+", 1), ("-", 1), ("*", 2), ("/", -1)):
            y = Term.number(constant)
            raw = binary(op, x, y)
            typed = binary(op, x.typed(width), y)
            if typed.width != width or typed.bounds != bounds:
                raise ValueError(f"unexpected result type for int{width} {op}")
            # Abstract away the operation itself. The proof covers the
            # conversion for every integer result, including negative values.
            wrap = z3.substitute(typed.value, (raw.value, RESULT))
            yield (
                f"-- int{width} {op}\n"
                f"example (n : Int) : {lean_term(wrap)} = signed {half} n :=\n"
                f"  wrap_eq_signed {half} n (by decide)\n"
            )


def interval_cases():
    # A safe rectangle touches the lower bound under multiplication. The
    # full-width rectangle can overflow for every operation below.
    for width in (8, 16, 32, 64):
        half = 1 << (width - 1)
        y = Term(Y, (-1, 2)).typed(width)
        for bounds in ((-half // 2, half // 4), (-half, half - 1)):
            x = Term(X, bounds).typed(width)
            for op, lemma in (("+", "add"), ("-", "sub"), ("*", "mul")):
                term = binary(op, x, y)
                if term.width != width:
                    raise ValueError("Unexpected arithmetic width")
                lo, hi = term.bounds
                actual = lean_term(term.value)
                if bounds == (-half, half - 1):
                    binders = ""
                    proof = f"SignedWrap.wrapped {half} (x {op} y) (by decide)"
                else:
                    binders = (
                        f" (hx : Bounds.Within ({bounds[0]}) ({bounds[1]}) x)"
                        f" (hy : Bounds.Within ({y.bounds[0]}) ({y.bounds[1]}) y)"
                    )
                    proof = f"SignedWrap.unchanged (Bounds.{lemma} hx hy (by decide)) (by decide)"
                yield (
                    f"example (x y : Int){binders} :\n"
                    f"  SignedWrap.Sound {half} ({lo}) ({hi}) {actual} (x {op} y) := {proof}"
                )


def control_cases():
    # Count every possible tuple of job indices, including repetitions.
    # The length check also excludes extra, out-of-range serial controls.
    for n, length in ((2, 4), (3, 12)):
        table = controls({"jobs": list(range(n))})
        if not all(type(i) is int and i >= 0 for order in table for i in order):
            raise ValueError("Expected natural job indices")
        names = list("abc"[:n])
        indices = ", ".join(f"{name}.val" for name in names)
        yield (
            f"example : let orders : List (List Nat) := {table}\n"
            f"          orders.length = {length} ∧ ∀ {' '.join(names)} : Fin {n},\n"
            f"            orders.count [{indices}] = "
            f"(if [{', '.join(names)}].Nodup then 2 else 0) := by decide"
        )


@dataclass(frozen=True)
class _Sum:
    """Trace addition in the scoring code without assigning the six buckets values."""

    term: str

    def __add__(self, other):
        return _Sum(f"({self.term} + {other.term})")

    def __radd__(self, other):
        # Counter.total starts with integer zero.
        return self if other == 0 else NotImplemented

    def __truediv__(self, other):
        return self, other


_BUCKETS = {
    "tp": ("different", "different"),
    "fp": ("match", "different"),
    "fn": ("different", "match"),
    "tn": ("match", "match"),
    "unknown_positive": ("different", "unknown"),
    "unknown_negative": ("match", "unknown"),
}


def score_terms(counts):
    summary = _summary(counts)
    terms = [summary[name] for name in _BUCKETS]
    for name in ("precision", "recall", "false_positive_rate", "unknown_rate"):
        rate = summary[name]
        n, d = rate["numerator"], rate["denominator"]
        # Symbolic division yields a pair. Concrete trials also check the
        # undefined branch, which has no floating point representation here.
        if rate["value"] != (n / d if d else None):
            raise ValueError(f"Inconsistent {name} value")
        terms.extend((n, d))
    if not all(isinstance(t, _Sum) or type(t) is int and t >= 0 for t in terms):
        raise ValueError("Expected nonnegative counts or symbolic sums")
    return (
        "[" + ", ".join(t.term if isinstance(t, _Sum) else str(t) for t in terms) + "]"
    )


def scoring_cases():
    # Verify the additive expressions emitted by _summary for arbitrary counts.
    symbolic = Counter({key: _Sum(name) for name, key in _BUCKETS.items()})
    yield (
        f"example ({' '.join(_BUCKETS)} : Nat) : "
        f"Scoring.report ⟨{', '.join(_BUCKETS)}⟩ = {score_terms(symbolic)} := by rfl"
    )
    # Separately compare actual counters with Lean's tally of the labeled rows.
    mixed = [key for i, key in enumerate(_BUCKETS.values(), 1) for _ in range(i)]
    predictions = {"different": "some true", "match": "some false", "unknown": "none"}
    for sample in [[], *([key] for key in _BUCKETS.values()), mixed]:
        rows = ", ".join(
            f"({str(label == 'different').lower()}, {predictions[prediction]})"
            for label, prediction in sample
        )
        yield (
            f"example : Scoring.report (Scoring.tally [{rows}]) = "
            f"{score_terms(Counter(sample))} := by decide"
        )


def publication_cases():
    # Remove each step and insert every event at each boundary. Also swap
    # publication with commit, roll back, and repeat a whole transaction.
    valid = ("begin", "write", "commit", "publish")
    traces = {
        (),
        valid,
        valid + valid,
        ("begin", "write", "publish", "commit"),
        ("begin", "write", "rollback", "publish"),
    }
    for i in range(len(valid) + 1):
        traces.add(valid[:i] + valid[i + 1 :])
        for event in (*valid, "rollback"):
            traces.add((*valid[:i], event, *valid[i:]))
    results = {"match": "accepted", "violation": "violation", "unknown": "unknown"}
    for trace in [None, *sorted(traces)]:
        events = (
            "none"
            if trace is None
            else "(some [" + ", ".join("." + e for e in trace) + "])"
        )
        for durable in (None, False, True):
            state = "none" if durable is None else f"(some {str(durable).lower()})"
            actual = verdict(None if trace is None else list(trace), durable)
            yield (
                f"example : Publication.verdict {events} {state} = "
                f".{results[actual]} := by decide"
            )


def schedule_cases():
    # Compare an ordered Python replay to the independent timestamp criterion.
    results = {"match": "accepted", "violation": "violation", "unknown": "unknown"}
    slots = {None: "empty", 2: "old", 3: "current"}
    for retry in (False, True):
        for events in orders(retry=retry):
            last = "retry" if retry else "invalidate"
            times = " ".join(
                str(events.index(e))
                for e in ("read", "fill", "commit", "invalidate", last)
            )
            for warm, (cached, slot) in product((False, True), slots.items()):
                result = assess(
                    events, warm=warm, retry=retry, before=2, after=3, cached=cached
                )
                yield (
                    f"example : CacheSchedule.assess "
                    f"(CacheSchedule.finalSlot {str(warm).lower()} {times}) "
                    f"(some .{slot}) = .{results[result]} := by decide"
                )


def contract_cases():
    # Include an unrecognized outcome and every ordering through three checks.
    outcomes = ("match", "unknown", "violation", "unsupported")
    results = {"match": "accepted", "violation": "violation", "unknown": "unknown"}
    for size in range(4):
        for checks in product(outcomes, repeat=size):
            values = ", ".join(f'"{check}"' for check in checks)
            actual = aggregate(list(checks))
            yield f"example : Contracts.aggregate [{values}] = .{results[actual]} := by decide"


def recovery_cases():
    # Keep integer 0 distinct from the string "0". Enumerate every interruption
    # point of every trace of up to two durable effects over these two keys.
    labels = {0: ".inl 0", "0": '.inr "0"'}

    def keys(values):
        return "[" + ", ".join(labels[v] for v in values) + "]"

    for expected, replayed in product(([], [0], [0, "0"], [0, 0]), ([], [0])):
        for size in range(3):
            for effects in product(labels, repeat=size):
                for split in range(size + 1):
                    interrupted = list(effects[:split])
                    resumed = list(effects[split:])
                    actual = once(expected, interrupted, resumed, replayed)
                    yield (
                        f"example : Recovery.once ({keys(expected)} : List (Sum Int String)) "
                        f"{keys(interrupted)} {keys(resumed)} {keys(replayed)} "
                        f"= {str(actual).lower()} := by decide"
                    )


def runtime_cases():
    for complete, unique, seen, failed in product(
        (False, True), (False, True), range(3), range(3)
    ):
        answer = resolved(complete, unique, seen, failed)
        yield (
            f"example : ObservedDispatch.resolved {str(complete).lower()} "
            f"{str(unique).lower()} {seen} {failed} = {str(answer).lower()} := by decide"
        )
    messages = [[], [0], [1], [0, 0], [0, 1], [1, 0]]
    for expected, received, complete in product(messages, messages, (False, True)):
        answer = classify(list(map(str, expected)), list(map(str, received)), complete)
        label = "matched" if answer == "match" else answer
        yield (
            f"example : Delivery.classify ({expected} : List Nat) {received} "
            f"{str(complete).lower()} = .{label} := by decide"
        )
    # A dirty key, a repeated key, changed durable rows, and a permutation.
    for expected, stop, reported, pending in [
        ([1, 2, 3], 2, [1, 2], 3),
        ([1, 2, 3], 1, [1, 2], 3),
        ([1, 2, 3], 2, [1, 2], 1),
        ([1, 2, 3], 2, [1, 2], 4),
        ([1, 2, 3], 2, [1, 1], 3),
        ([1, 2, 3], 2, [1, 4], 3),
        ([1, 2, 2], 1, [1], 2),
        ([1, 2], 1, [1], 2),
    ]:
        for visible, survived in product((reported, [], [2, 1]), repeat=2):
            valid = valid_cut(expected, stop, reported, pending, visible, survived)
            yield (
                f"example : Crash.validCut ({expected} : List Nat) {stop} {reported} "
                f"{pending} {visible} {survived} = {str(valid).lower()} := by decide"
            )


def main():
    toolchain = (ROOT / "lean-toolchain").read_text(encoding="utf-8").strip()
    version = toolchain.removeprefix("leanprover/lean4:v")
    installed = subprocess.check_output(["lean", "--version"], text=True)
    if not installed.startswith(f"Lean (version {version},"):
        raise ValueError(f"Expected {toolchain}, found {installed.strip()}")
    proofs = [
        (ROOT / "proofs" / name).read_text(encoding="utf-8")
        for name in (
            "SignedWrap.lean",
            "Division.lean",
            "Bounds.lean",
            "JointOutcome.lean",
            "Scoring.lean",
            "Publication.lean",
            "CacheSchedule.lean",
            "Contracts.lean",
            "Recovery.lean",
            "RuntimeEvidence.lean",
        )
    ]
    operations = list(operation_cases())
    division = list(division_cases())
    wrapping = list(wrapping_cases())
    bounds = list(interval_cases())
    orders = list(control_cases())
    scores = list(scoring_cases())
    publications = list(publication_cases())
    schedules = list(schedule_cases())
    contracts = list(contract_cases())
    recoveries = list(recovery_cases())
    runtime = list(runtime_cases())
    groups = (
        operations,
        division,
        wrapping,
        bounds,
        orders,
        scores,
        publications,
        schedules,
        contracts,
        recoveries,
        runtime,
    )
    if tuple(map(len, groups)) != (11, 16, 16, 24, 2, 9, 93, 96, 85, 136, 180):
        raise ValueError("Incomplete set of Lean obligations")
    cases = operations + division + wrapping + bounds
    subprocess.run(
        ["lean", "-DwarningAsError=true", "--stdin"],
        cwd=ROOT,
        input="\n".join(
            [
                *proofs,
                *cases,
                *orders,
                *scores,
                *publications,
                *schedules,
                *contracts,
                *recoveries,
                *runtime,
            ]
        ),
        encoding="utf-8",
        check=True,
    )
    print(
        f"Lean verified {len(cases)} arithmetic and predicate cases, "
        f"{len(orders)} serial control tables, the joint outcome criterion, "
        f"scoring invariants, {len(scores)} scoring checks, "
        f"{len(publications)} publication checks, {len(schedules)} cache schedule checks, "
        f"{len(contracts)} contract checks, {len(recoveries)} recovery checks and "
        f"{len(runtime)} dispatch, delivery and crash checks."
    )


if __name__ == "__main__":
    main()
