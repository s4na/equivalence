"""Check container aliases and partial write evidence independently of parsing."""

import unittest
from tempfile import TemporaryDirectory

from equivalence.rails_graph import Evidence


class Containers(unittest.TestCase):
    def setUp(self):
        self.graph = Evidence(self.enterContext(TemporaryDirectory()))

    def test_alias_inherits_guards_without_attaching_sibling_fields(self):
        graph = self.graph
        value = graph.emit("input", "value", None)
        other = graph.emit("input", "other", None)
        guard = graph.emit("guard", "inside", None)
        outer = graph.emit("guard", "outside", None)
        source = graph.emit("transform", "hash", None, [value, other, guard])
        graph.fields[source] = {"name": value, "extra": other}
        graph.literal_keys[source] = {"name": True, "extra": False}
        alias = graph.emit("binding", "copy", None, [source, outer, outer])
        self.assertEqual(graph.nodes[alias]["guards"], [outer, guard])
        self.assertEqual(graph.fields[alias], graph.fields[source])
        self.assertEqual(graph.literal_keys[alias], {"name": True, "extra": False})
        self.assertEqual(graph.inputs([graph.fields[alias]["name"]]), ["value"])

    def test_missing_branch_keys_remain_optional_for_later_writes(self):
        graph = self.graph
        value = graph.emit("input", "value", None)
        guard = graph.emit("guard", "enabled", None)
        left = graph.emit("transform", "hash", None)
        right = graph.emit("transform", "hash", None)
        graph.fields[left] = {"key": value}
        graph.fields[right] = {}
        choice = graph.emit("branch", "choose", None, [left, right, guard])
        self.assertNotIn(choice, graph.fields)
        candidate = graph.alternatives_by_key[choice]["key"]
        self.assertIn(candidate, graph.optional_values)
        self.assertEqual(graph.nodes[candidate]["guards"], [guard])
        merged = graph.emit("merge", "update", None, [left, choice])
        self.assertIn(graph.alternatives_by_key[merged]["key"], graph.optional_values)
        self.assertEqual(graph.gaps, [{"reason": "ambiguous structured value"}])
