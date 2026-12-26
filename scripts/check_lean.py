"""Check arithmetic and predicate proofs against actual Z3 translations."""

import subprocess
import sys
from pathlib import Path

import z3

ROOT = Path(__file__).resolve().parents[1]
# Always check this checkout, even with an older wheel in the environment.
sys.path.insert(0, str(ROOT / "src"))
from equivalence.model import Term, binary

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


def main():
    toolchain = (ROOT / "lean-toolchain").read_text(encoding="utf-8").strip()
    version = toolchain.removeprefix("leanprover/lean4:v")
    installed = subprocess.check_output(["lean", "--version"], text=True)
    if not installed.startswith(f"Lean (version {version},"):
        raise ValueError(f"Expected {toolchain}, found {installed.strip()}")
    proofs = [
        (ROOT / "proofs" / name).read_text(encoding="utf-8")
        for name in ("SignedWrap.lean", "Division.lean")
    ]
    operations = list(operation_cases())
    division = list(division_cases())
    wrapping = list(wrapping_cases())
    if (len(operations), len(division), len(wrapping)) != (11, 16, 16):
        raise ValueError("Incomplete set of Lean obligations")
    cases = operations + division + wrapping
    subprocess.run(
        ["lean", "-DwarningAsError=true", "--stdin"],
        cwd=ROOT,
        input="\n".join([*proofs, *cases]),
        encoding="utf-8",
        check=True,
    )
    print(f"Lean verified {len(cases)} Z3 translations.")


if __name__ == "__main__":
    main()
