"""Concrete regression cases for the model operations checked by Lean."""

import unittest

import z3

from equivalence.model import Term, Unsupported, binary


class ModelSemantics(unittest.TestCase):
    def test_floor_and_truncated_quotients_and_remainders(self):
        for n, d, ruby, go in (
            (7, 3, (2, 1), (2, 1)),
            (-7, 3, (-3, 2), (-2, -1)),
            (7, -3, (-3, -2), (-2, 1)),
            (-7, -3, (2, -1), (2, -1)),
            (-6, 3, (-2, 0), (-2, 0)),
        ):
            for floor, expected in ((True, ruby), (False, go)):
                with self.subTest(n=n, d=d, ruby=floor):
                    a, b = Term.number(n), Term.number(d)
                    actual = tuple(
                        z3.simplify(binary(op, a, b, ruby=floor).value).as_long()
                        for op in ("/", "%")
                    )
                    self.assertEqual(actual, expected)

    def test_unsupported_divisors(self):
        for d in (Term.number(0), Term(z3.Int("d"), (1, 2))):
            with self.assertRaises(Unsupported):
                binary("/", Term.number(1), d)

    def test_signed_limits_and_remainder(self):
        for bits in (8, 16, 32, 64):
            low, high = -(2 ** (bits - 1)), 2 ** (bits - 1) - 1
            for n, op, d, expected in (
                (high, "+", 1, low),
                (low, "-", 1, high),
                (low, "*", 2, 0),
                (low, "/", -1, low),
                (low, "%", -1, 0),
            ):
                with self.subTest(bits=bits, op=op):
                    actual = binary(op, Term.number(n).typed(bits), Term.number(d))
                    self.assertEqual(z3.simplify(actual.value).as_long(), expected)
                    self.assertEqual(actual.width, bits)
                    self.assertLessEqual(actual.bounds[0], expected)
                    self.assertGreaterEqual(actual.bounds[1], expected)
