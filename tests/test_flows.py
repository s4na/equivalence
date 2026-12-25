import json
import tempfile
import unittest
from pathlib import Path

from equivalence.cli import main
from equivalence.flows import LAYERS, compare_case, flows


def sample():
    return {
        **{name: {} for name in LAYERS},
        "request": {"method": "GET", "path": "/?a=1"},
        "http": {"status": 200, "body": {"price": 3}},
    }


class FlowTests(unittest.TestCase):
    def test_layers_use_typed_values_and_escaped_pointers(self):
        left, right = sample(), sample()
        left["params"] = {"x/~": [True], "y": None}
        right["params"] = {"x/~": [1]}
        right["mysql"] = {"read": [1]}
        result = compare_case(left, right)
        self.assertEqual(result["result"], "different")
        self.assertEqual(result["layers"]["http"]["result"], "match")
        self.assertEqual(result["layers"]["params"]["paths"], ["/x~1~0/0", "/y"])
        self.assertEqual(result["layers"]["mysql"]["paths"], ["/read"])

    def test_unknown_and_counterexample_are_distinct(self):
        a, b = sample(), sample()
        del a["search"]
        b["issues"] = {"mysql": ["unknown SQL"]}
        self.assertEqual(compare_case(a, b)["result"], "unknown")
        b["http"]["body"] = {}
        self.assertEqual(compare_case(a, b)["result"], "different")
        b["request"]["path"] = "/?a=2"
        self.assertEqual(compare_case(a, b)["result"], "unknown")
        report = flows({"one": a}, {"two": b})
        self.assertEqual(report["counts"], {"unknown": 2})

    def test_command_verdicts_and_escaped_html(self):
        with tempfile.TemporaryDirectory() as root:
            left, right, page = (
                Path(root) / name for name in ("left", "right", "index.html")
            )
            args = ["flows", "--left", str(left), "--right", str(right)]
            row = sample()
            row["links"] = {"vary.<svg>": ["/http/body/<svg>"]}
            left.write_text(json.dumps({"<script>": row}))
            right.write_bytes(left.read_bytes())
            self.assertEqual(main([*args, "--html", str(page)]), 0)
            self.assertNotIn("<script>", page.read_text())
            self.assertNotIn("<svg>", page.read_text())
            row["links"]["price"] = ["overrides.price"]
            right.write_text(json.dumps({"<script>": row}))
            self.assertEqual(main(args), 1)
            del row["links"]
            right.write_text(json.dumps({"<script>": row}))
            self.assertEqual(main(args), 2)
