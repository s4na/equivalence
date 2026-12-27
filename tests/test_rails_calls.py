"""Check resolver boundaries independently of routes and HTTP actions."""

import tempfile
import unittest
from pathlib import Path

from equivalence.discovery import children, field
from equivalence.rails_calls import Call, dispatch
from equivalence.rails_collections import array_call
from equivalence.rails_expressions import bind_arguments
from equivalence.rails_graph import Evidence
from equivalence.rails_trace import Trace


class CallResolution(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.root / "app/controllers").mkdir(parents=True)

    def expression(self, ctx, source):
        path = "app/expression.rb"
        (self.root / path).write_text(source)
        return ctx.parse(path).named_children[0]

    def test_resolved_helper_without_a_value_stops_dispatch(self):
        ctx = Trace(self.root)
        (self.root / "app/controllers/items_controller.rb").write_text(
            "class ItemsController < ActionController::API; def finish; head :ok; end; end"
        )
        ctx.controller = ctx.index.controller("items", "index")
        node = self.expression(ctx, "finish()")
        self.assertIsNone(dispatch(ctx, {}, Call(node, "finish", None, [], [])))
        self.assertIsNone(ctx.implicit)
        self.assertEqual(ctx.gaps, [])

    def test_default_argument_sees_the_preceding_binding(self):
        ctx = Trace(self.root)
        method = self.expression(ctx, "def scale(value, unit: value); end")
        params = children(field(method, "parameters"))
        local = {}
        value = ctx.emit("input", "amount", None)
        bind_arguments(ctx, local, params, [params[0]], [value])
        self.assertEqual(ctx.nodes[local["unit"]]["parents"], [local["value"]])
        self.assertEqual(ctx.inputs([local["unit"]]), ["amount"])
        self.assertEqual(ctx.gaps, [])

    def test_array_lookup_defers_unknown_methods_without_a_gap(self):
        ctx = Evidence(self.root)
        item = ctx.emit("input", "value", None)
        source = ctx.emit("transform", "array", None, [item])
        ctx.elements[source] = [item]
        node = self.expression(ctx, "rows.first")
        read = Call(node, "first", source, [], [])
        result = array_call(ctx, read)
        self.assertEqual(ctx.nodes[result]["parents"], [item])
        self.assertIs(array_call(ctx, read._replace(name="size")), NotImplemented)
        self.assertEqual(ctx.gaps, [])
