import json
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from equivalence import Capture, graphs
from equivalence.cli import main
from equivalence.graphs import project


def edge(a, b, kind="data"):
    return {"from": a, "to": b, "kind": kind}


def program():
    nodes = [
        {"kind": "entry"},
        {"kind": "statement", "inputs": ["color"]},
        {"kind": "branch", "text": "permitted"},
        {"kind": "statement", "effects": ["search"], "text": "query"},
        {"kind": "statement", "effects": ["mysql"], "text": "read"},
        {"kind": "return", "responses": ["200"]},
        {"kind": "return", "responses": ["422"]},
        {"kind": "return", "responses": ["500"]},
    ]
    edges = [edge(i, i + 1, "control") for i in range(5)] + [
        edge(2, 6, "control"),
        edge(1, 2),
        edge(1, 3, "argument"),
        edge(3, 4, "result"),
        edge(4, 5),
        edge(5, 1, "inferred"),
    ]
    return {"graphs": {"GET /items": {"entry": 0, "nodes": nodes, "edges": edges}}}


def capture():
    sample = Capture("GET /items")
    app = sample.record("application", "red", 0)
    lookup = sample.record("search", {"ids": [1]}, app)
    item = sample.record("mysql", {"id": 1}, lookup)
    return {
        "graphs": {
            "cold": sample.finish(
                {"status": 200}, item, coverage={"search": 1, "mysql": 1, "cache": 0}
            )
        }
    }


class GraphComparison(unittest.TestCase):
    def test_static_projection(self):
        a = program()
        b = deepcopy(a)
        b["graphs"]["GET /items"]["edges"][-3] = edge(1, 4, "argument")
        row = graphs(a, b)["endpoints"][0]
        self.assertEqual(row["result"], "different")
        self.assertEqual(row["analysis"][0]["reachable"], 7)
        layers = row["layers"]
        self.assertEqual(layers["response"]["shared"], 2)
        self.assertEqual(
            layers["dependencies"]["changes"]["search → mysql"][0]["path"], [3, 4]
        )
        self.assertEqual(layers["operations"]["result"], "match")
        self.assertEqual(graphs(a, a)["counts"], {"unknown": 1})

    def test_chain_requires_the_same_query_to_reach_the_response(self):
        graph = program()["graphs"]["GET /items"]
        graph["nodes"].append(
            {"kind": "statement", "effects": ["mysql"], "text": "other"}
        )
        graph["edges"].remove(edge(4, 5))
        graph["edges"].extend([edge(0, 8, "call"), edge(8, 5)])
        layers, _ = project(graph, {})
        self.assertEqual(layers["dependencies"]["search → mysql"]["path"], [3, 4])
        self.assertEqual(layers["dependencies"]["mysql → http.200"]["path"], [8, 5])
        self.assertFalse(layers.get("chains"))

    def test_data_path_keeps_terminal_expression_without_inventing_a_service(self):
        graph = program()["graphs"]["GET /items"]
        graph["nodes"].append({"kind": "statement", "text": "derived"})
        graph["edges"].extend([edge(1, 8, "call"), edge(1, 8)])
        layers, _ = project(graph, {})
        self.assertEqual(layers["expressions"]["derived"]["path"], [8])
        self.assertNotIn("derived", layers["operations"])

    def test_unstable_parameter_ids(self):
        a = program()
        a["graphs"]["GET /items"]["nodes"][1].update(kind="parameter", text="tag@23")
        b = deepcopy(a)
        b["graphs"]["GET /items"]["nodes"][1]["text"] = "tag@42"
        self.assertEqual(graphs(a, b)["counts"], {"unknown": 1})

    def test_flipped_branch(self):
        a = program()
        links = a["graphs"]["GET /items"]["edges"]
        links[2]["label"] = "true"
        links[5]["label"] = "false"
        b = deepcopy(a)
        links[2]["label"], links[5]["label"] = "false", "true"
        report = graphs(a, b)
        self.assertEqual(report["layer_counts"]["branches"], {"different": 1})

    def test_incomplete(self):
        a = capture()
        for key, value in (
            ("coverage", {}),
            ("coverage", {"cache": 0, "mysql": 2, "search": 1}),
            ("edges", [edge(0, 1)]),
            ("edges", [edge(-1, 1)]),
            ("nodes", []),
        ):
            with self.subTest(key=key):
                b = deepcopy(a)
                b["graphs"]["cold"][key] = value
                report = graphs(a, b, runtime=True)
                self.assertEqual(report["counts"], {"unknown": 1})
                self.assertEqual(report["layer_counts"]["mysql"], {"unknown": 1})

    def test_event_links_and_order(self):
        a = capture()
        b = deepcopy(a)
        b["graphs"]["cold"]["edges"][2] = edge(1, 3)
        report = graphs(a, b, runtime=True)
        self.assertEqual(report["counts"], {"different": 1})
        self.assertEqual(report["layer_counts"]["response"], {"match": 1})
        b["graphs"]["cold"]["nodes"][0]["value"] = "GET /elsewhere"
        self.assertEqual(graphs(a, b, runtime=True)["counts"], {"unknown": 1})

    def test_cli(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp) / "sample.json"
            p.write_text(json.dumps(capture()))
            args = ["graphs", "--observed", "--left", str(p), "--right", str(p)]
            self.assertEqual(main(args), 0)
            self.assertEqual(
                main([*args, "--endpoint", "cold", "--endpoint", "other"]), 2
            )
