"""Shared symbolic representation. Adapters supply expressions and guarded exits."""

from dataclasses import dataclass, field

import z3


class Unsupported(Exception):
    """A feature has no sound translation in the current model."""


def require(condition, reason):
    if not condition:
        raise Unsupported(reason)


def span(bits):
    return -(1 << (bits - 1)), (1 << (bits - 1)) - 1


@dataclass(frozen=True)
class Term:
    value: z3.ExprRef
    bounds: tuple[int, int] | None = None
    width: int | None = None

    @classmethod
    def number(cls, n):
        return cls(z3.IntVal(n), (n, n))

    def boolean(self):
        require(z3.is_bool(self.value), "expected a Boolean condition")
        return self.value

    def typed(self, bits):
        require(
            self.bounds and self.width in (None, bits), "incompatible integer types"
        )
        lo, hi = span(bits)
        require(
            lo <= self.bounds[0] and self.bounds[1] <= hi,
            "conversion outside type range",
        )
        return Term(self.value, self.bounds, bits)


def binary(op, a, b, *, ruby=False):
    x, y = a.value, b.value
    if op in ("&&", "||"):
        combine = z3.And if op == "&&" else z3.Or
        return Term(combine(a.boolean(), b.boolean()))
    require(x.sort() == y.sort(), "different operand types")
    if op in ("==", "!="):
        return Term(x == y if op == "==" else x != y)
    require(a.bounds and b.bounds, "expected signed integers")
    if op in ("<", ">", "<=", ">="):
        return Term({"<": x < y, ">": x > y, "<=": x <= y, ">=": x >= y}[op])
    if op in ("/", "%"):
        require(
            z3.is_int_value(z3.simplify(y)) and b.bounds[0] == b.bounds[1] != 0,
            "expected constant nonzero divisor",
        )
        divisor = b.bounds[0]
        if ruby:
            q = x / divisor if divisor > 0 else (-x) / (-divisor)
        else:
            magnitude = z3.Abs(x) / abs(divisor)
            q = z3.If((x < 0) == (divisor < 0), magnitude, -magnitude)
        value = q if op == "/" else x - q * divisor
        limit = max(map(abs, a.bounds)) if op == "/" else abs(divisor) - 1
        width = a.width or b.width
        if width:
            lo, hi = span(width)
            if limit > hi:
                return Term((value - lo) % (1 << width) + lo, (lo, hi), width)
        return Term(value, (-limit, limit), width)
    require(op in ("+", "-", "*"), "unsupported arithmetic")
    width = a.width or b.width
    if width:
        a.typed(width)
        b.typed(width)
    limits = []
    for left in a.bounds:
        for right in b.bounds:
            limits.append({"+": left + right, "-": left - right, "*": left * right}[op])
    bounds = min(limits), max(limits)
    value = {"+": x + y, "-": x - y, "*": x * y}[op]
    if width:
        lo, hi = span(width)
        if bounds[0] < lo or bounds[1] > hi:
            value = (value - lo) % (1 << width) + lo
            bounds = lo, hi
    return Term(value, bounds, width)


@dataclass(frozen=True)
class Reply:
    status: int
    fields: dict[str, Term]


@dataclass
class Graph:
    # Names represent request sources, independent of local variable names.
    inputs: dict[str, tuple[int, int] | None] = field(default_factory=dict)
    calls: list[tuple[str, str]] = field(default_factory=list)
    exits: list[tuple[z3.BoolRef, Reply]] = field(default_factory=list)

    def read(self, key, bits=None, result_bits=None):
        bounds = span(bits) if bits else None
        require(
            key not in self.inputs or self.inputs[key] == bounds,
            "inconsistent input types",
        )
        self.inputs[key] = bounds
        return Term(z3.Int(key), bounds or (-(1 << 63), (1 << 63) - 1), result_bits)
