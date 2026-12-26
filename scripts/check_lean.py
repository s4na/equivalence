"""Check arithmetic proofs, the joint outcome criterion and serial controls."""

import subprocess
import sys
from pathlib import Path

import z3

ROOT = Path(__file__).resolve().parents[1]
# Always check this checkout, even with an older wheel in the environment.
sys.path.insert(0, str(ROOT / "src"))
from equivalence.model import Term, binary
from equivalence.races import controls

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
        )
    ]
    operations = list(operation_cases())
    division = list(division_cases())
    wrapping = list(wrapping_cases())
    bounds = list(interval_cases())
    orders = list(control_cases())
    groups = (operations, division, wrapping, bounds, orders)
    if tuple(map(len, groups)) != (11, 16, 16, 24, 2):
        raise ValueError("Incomplete set of Lean obligations")
    cases = operations + division + wrapping + bounds
    subprocess.run(
        ["lean", "-DwarningAsError=true", "--stdin"],
        cwd=ROOT,
        input="\n".join([*proofs, *cases, *orders]),
        encoding="utf-8",
        check=True,
    )
    print(
        f"Lean verified {len(cases)} arithmetic and predicate cases, "
        f"{len(orders)} serial control tables and the joint outcome criterion."
    )


if __name__ == "__main__":
    main()
