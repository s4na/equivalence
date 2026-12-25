import base64
import unittest

from equivalence import Unsupported
from equivalence.flow import Execution
from equivalence.follow import expand, response


class TraceTest(unittest.TestCase):
    def test_json_precision(self):
        def digest(body):
            return response(
                {"body": base64.b64encode(body.encode()), "status": 200, "location": ""}
            )[0]["body"]

        self.assertNotEqual(
            digest('{"v":9007199254740992.0}'), digest('{"v":9007199254740993.0}')
        )
        self.assertEqual(digest('{"v":1.0,"n":20}'), digest('{"n":2e1,"v":1}'))
        self.assertNotEqual(digest('{"v":1,"v":2}'), digest('{"v":2}'))
        self.assertNotEqual(digest("0"), digest('["number",0]'))

    def test_selection(self):
        self.assertEqual(
            expand(["GET /a/:n", "/b/{m}", "/c?q=x"], ["2", "3"]),
            ["/a/2", "/a/3", "/b/2", "/b/3", "/c?q=x"],
        )
        for path in ["POST /a", "//host/a", "/../b", "/a#z"]:
            with self.assertRaises(Unsupported):
                expand([path], [])

    def test_parameter_isolation(self):
        trace = Execution()
        parent = trace.frames[-1]
        for name, value in (("first", "n:7"), ("second", "n:8")):
            source = trace.add("input", name)
            trace.put(parent, name, value, source)
            trace.read(parent, name, value, trace.add("step", name))
        trace.enter({"text": "price"}, parent, {"x": "n:7", "y": "n:8"})
        edges = [
            (trace.nodes[e["from"]]["text"], trace.nodes[e["to"]]["text"])
            for e in trace.edges
            if e["kind"] == "argument"
        ]
        self.assertEqual(edges, [("first", "x"), ("second", "y")])

    def test_no_link_by_event_order(self):
        trace = Execution()
        for phase, values in [
            ("input", {"value": "ref:1"}),
            ("transform", {"before": "ref:1", "after": "ref:2"}),
            ("filter", {"arg": "ref:3"}),
            ("filter", {"arg": "ref:2"}),
        ]:
            trace.consume({"phase": phase, "text": phase, "vars": values})
        self.assertEqual(
            [
                (e["from"], e["to"])
                for e in trace.edges
                if e["kind"] in ("data", "argument")
            ],
            [(1, 2), (2, 4)],
        )
