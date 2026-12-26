"""Check the signed-wrap proof against the actual Z3 translation."""

import subprocess
import sys
from pathlib import Path

import z3

ROOT = Path(__file__).resolve().parents[1]
# Always check this checkout, even with an older wheel in the environment.
sys.path.insert(0, str(ROOT / "src"))
from equivalence.model import Term, binary

RESULT = z3.Int("unbounded_result")
OPERATORS = {z3.Z3_OP_ADD: "+", z3.Z3_OP_SUB: "-", z3.Z3_OP_MOD: "%"}


def lean_term(expr):
    """Render the small integer fragment supported by the proof, failing closed."""
    if expr.eq(RESULT):
        return "n"
    if z3.is_int_value(expr):
        return f"({expr.as_long()})"
    op = OPERATORS.get(expr.decl().kind())
    if op is None or expr.num_args() != 2:
        raise ValueError(f"unsupported wrap expression: {expr}")
    left, right = expr.children()
    if op == "%" and not (z3.is_int_value(right) and right.as_long() > 0):
        raise ValueError("expected a positive, constant modulus")
    return f"({lean_term(left)} {op} {lean_term(right)})"


def obligations():
    for width in (8, 16, 32, 64):
        half = 1 << (width - 1)
        bounds = (-half, half - 1)
        x = Term(z3.Int("x"), bounds)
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
    proof = (ROOT / "proofs" / "SignedWrap.lean").read_text(encoding="utf-8")
    cases = list(obligations())
    if len(cases) != 16:
        raise ValueError("Expected all four operations at each of four widths")
    subprocess.run(
        ["lean", "-DwarningAsError=true", "--stdin"],
        cwd=ROOT,
        input="\n".join([proof, *cases]),
        encoding="utf-8",
        check=True,
    )
    print(f"Lean verified signed wrapping for {len(cases)} Z3 translations.")


if __name__ == "__main__":
    main()
