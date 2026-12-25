import base64
import unittest

from equivalence import Unsupported
from equivalence.flow import Execution
from equivalence.follow import details, expand, response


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


class RecordFlow(unittest.TestCase):
    def render(
        self, member="ref:item", owner="ref:item", query="ref:search", visible=True
    ):
        trace = Execution()

        def visit(phase, **args):
            trace.consume(
                {"phase": phase, "text": phase, "vars": args, "in_body": visible}
            )

        visit("search_start", query="ref:search")
        visit("search", **{"$query": "ref:search"})
        visit("relation", query="ref:search")
        visit("mysql")
        visit("relation", query="ref:search")
        visit("mysql")
        visit("rows", item="ref:unused")
        visit("rows", item="ref:item")
        visit("results", query=query, item=member)
        visit("template")
        visit("attribute", owner=owner, value="s:name")
        visit("rendered")
        graph = trace.build(
            {"events": [], "partial": False, "pattern": "index", "status": 200}
        )
        return graph, details(graph | {"http": {}})

    def test_rendered_member(self):
        graph, report = self.render()
        trail = report["paths"]["search → mysql → http.200"]
        self.assertEqual(
            [graph["nodes"][i]["kind"] for i in trail],
            ["search", "mysql", "rows", "record", "attribute", "rendered", "response"],
        )
        self.assertEqual(trail[1], 4)

    def test_unrelated_objects(self):
        for change in (
            {"query": "ref:other"},
            {"member": "ref:missing"},
            {"owner": "ref:unused"},
            {"visible": False},
        ):
            with self.subTest(**change):
                _, report = self.render(**change)
                self.assertEqual(report["chains"], {})

    def test_redis_key_and_outcome(self):
        trace = Execution()
        trace.consume(
            {
                "phase": "redis",
                "text": "GET",
                "outcome": "miss",
                "vars": {"key": "s:digest"},
            }
        )
        trace.consume(
            {
                "phase": "operation",
                "text": "redis:GET",
                "vars": {"argument": "s:digest"},
            }
        )
        trace.consume(
            {"phase": "operation", "text": "redis:GET", "vars": {"argument": "s:other"}}
        )
        graph = trace.build(
            {"events": [], "partial": False, "pattern": "index", "status": 200}
        )
        first, second, third = graph["nodes"][1:4]
        self.assertEqual(first["fingerprint"], second["fingerprint"])
        self.assertNotEqual(first["fingerprint"], third["fingerprint"])
        self.assertEqual(first["outcome"], "miss")
