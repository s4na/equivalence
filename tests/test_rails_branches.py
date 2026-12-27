"""Check branch joins and callback continuation without loading a Rails tree."""

import unittest
from types import SimpleNamespace

from equivalence.rails_branches import Branches, EndPath, PathState, pending_response


class Recorder(Branches):
    def __init__(self):
        self.calls = []
        self.gaps = []
        self.guards = [1]
        self.writes = {"unit": 1}
        self.implicit = (2,)
        self.exits = [["caller"]]

    def gap(self, reason, _node):
        self.gaps.append(reason)

    def expr(self, node, env, *, tail):
        self.calls.append((node.type, env["key"], self.writes["unit"], self.guards[:]))
        self.writes["unit"] += 1
        if node.type == "return":
            self.exits[-1].append("return")
            raise EndPath
        env["key"] = node.type


class BranchPaths(unittest.TestCase):
    def test_equal_paths_preserve_the_existing_response_condition(self):
        self.assertIsNone(pending_response([1], []))
        self.assertIsNone(pending_response([1], [None, None]))
        self.assertEqual(pending_response([1], [(), ()]), ())
        self.assertEqual(pending_response([1], [(2,), (2,)]), (2,))

    def test_disagreement_preserves_outer_and_inner_guards_once(self):
        self.assertEqual(pending_response([1, 2], [(2, 3), None, ()]), (1, 2, 3))

    def test_a_return_in_the_remainder_stops_before_the_next_statement(self):
        ctx = Recorder()
        original = ctx.writes, ctx.guards
        path = PathState(None, {"unit": 7}, {"key": "before"}, (1, 2), None)
        inner = [SimpleNamespace(type=op) for op in ("branch", "write")]
        outer = [SimpleNamespace(type=op) for op in ("return", "later")]
        ctx._after_response(None, path, ((inner, 1), (outer, 0)))
        self.assertEqual(
            ctx.calls, [("write", "before", 7, [1, 2]), ("return", "write", 8, [1, 2])]
        )
        self.assertIs(ctx.writes, original[0])
        self.assertIs(ctx.guards, original[1])
        self.assertEqual(ctx.writes, {"unit": 1})
        self.assertEqual(ctx.implicit, (2,))
        self.assertEqual(ctx.exits, [["caller"]])
        self.assertEqual(len(ctx.gaps), 1)
