# Compare standalone integer functions

**English** · [日本語](functions.ja.md) · [Guides](README.md)

Use `equiv compare-functions` for calculations with one integer argument.
It reads Go and Ruby files without importing, compiling or running them.
For HTTP handlers, use [endpoint comparison](compare.md).

## Find a boundary

Install the [CLI](development.md) and try these functions.

```sh
work=$(mktemp -d)
cat > "$work/calc.go" <<'GO'
package main
func increment(x int) int { return x + 1 }
func ready(x int) bool { return x >= 8 }
GO
cat > "$work/calc.rb" <<'RUBY'
def increment(value)
  value + 1
end
def ready(value)
  value > 8
end
RUBY

equiv compare-functions --left "$work/calc.go" --right "$work/calc.rb" \
  --function increment --input-bits 32
```

Expect `{"equivalent": 1}` and exit **0**. Every signed 32-bit input fits
the addition because Go still uses 64-bit `int` operations in this model.
Now include both functions and the full signed 64-bit input range.

```sh
equiv compare-functions --left "$work/calc.go" --right "$work/calc.rb" \
  --json "$work/results.json"
```

Expect `{"different": 2}` and exit **1**. Look at `witness.argument` for
each function in the private report. At `8`, the two comparisons disagree.
At `9223372036854775807`, adding one wraps to the minimum signed 64-bit
value in Go. Ruby returns the next positive integer.

Repeat `--function` to select names. Without it, the command checks the
union of names in both files. For a round trip, compare the original to
the translation, then the translation to the restored version. Also
compare the original and restored files directly. They can agree even
when the intermediate version differs. Use a fresh file for each report.

## Use Python

Run this example from the directory containing the two files.

```python
from equivalence import compare_functions

report = compare_functions("calc.go", "calc.rb", ["ready"], input_bits=32)
assert report["functions"][0]["witness"] == {"argument": 8}
```

## Scope

- Supply valid, self-contained UTF-8 source. Use Go `package main` with
  functions taking one `int` and returning `int` or `bool`, or top-level Ruby
  methods with one positional parameter. Ruby also supports single-line
  definitions such as `def adjust(x) = -x`. Names start with a lowercase
  ASCII letter and contain ASCII letters, digits or underscores.
- Use a single expression or one complete `if`/`else` with one result per
  branch. Write explicit returns in Go. Supported expressions include
  decimal integers, Booleans, parentheses, `+`, `-`, `*`, comparisons,
  Boolean `!`, `&&` and `||`. The model assumes ordinary built-in operators.
  It omits calls, assignments, division, remainder and Ruby truthiness.
- The input width is 64 by default. `--input-bits 32` changes only the
  input range. Each Go `int` operation can wrap, including in conditions.
  Ruby integers can grow beyond 64 bits. Integer and Boolean results
  remain distinct.
- Use regular files up to 1 MiB with 1 to 64 declarations, up to 512
  syntax nodes per function and decimal literals up to 31 digits.
  Intermediate untyped Go constants are limited to 127 magnitude bits.
- A missing function, unsupported syntax, ambiguous definition or
  inconclusive proof yields `unknown` and exit **2** unless another
  function differs. A difference takes precedence. File-level errors
  can prevent all comparisons.
