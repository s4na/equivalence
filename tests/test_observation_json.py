"""Test JSON fidelity independently of HTTP replay and trace requirements."""

import unittest
from decimal import Decimal

from equivalence import Unsupported, observation_json, runtime
from equivalence.observation_json import load_observations, observation_key, read_json


class ObservationJSON(unittest.TestCase):
    def test_runtime_still_exposes_the_same_functions(self):
        for name in ("load_observations", "observation_key", "read_json"):
            self.assertIs(getattr(runtime, name), getattr(observation_json, name))

    def test_preserve_large_decimals_and_refuse_a_lossy_round_trip(self):
        data = '{"amount":9007199254740993.00}'
        exact = load_observations(data)
        self.assertIsInstance(exact["amount"], Decimal)
        self.assertEqual(exact["amount"], Decimal(9_007_199_254_740_993))
        with self.assertRaisesRegex(Unsupported, "inexact JSON number"):
            read_json(data)
        self.assertEqual(read_json('{"amount":0.125}'), {"amount": 0.125})

    def test_keys_preserve_types_and_array_order_but_ignore_object_order(self):
        values = [True, 1, 1.0, "1"]
        self.assertEqual(len({observation_key(value) for value in values}), 4)
        self.assertNotEqual(observation_key(values), observation_key(values[::-1]))
        self.assertEqual(
            observation_key({"a": Decimal("1.00"), "b": [True]}),
            observation_key({"b": [True], "a": 1.0}),
        )

    def test_reject_nested_duplicate_keys_and_non_finite_values(self):
        for load in (load_observations, read_json):
            with self.subTest(loader=load.__name__):
                with self.assertRaisesRegex(Unsupported, "duplicate observation key"):
                    load('[{"value":1,"value":1}]')
                for value in ("NaN", "Infinity", "-Infinity"):
                    with self.assertRaisesRegex(Unsupported, "non-finite observation"):
                        load("[" + value + "]")
