"""Exercise the same raw query through Rack and the compiled HTTP mux."""

import hashlib
import shutil
import tempfile
import unittest
from pathlib import Path

from equivalence.follow import follow

APPS = Path(__file__).resolve().parents[1] / "apps"


class RawQuery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.rails = shutil.copytree(APPS / "rails", Path(tmp.name) / "rails")
        self.go = shutil.copytree(APPS / "go", Path(tmp.name) / "go")
        action = self.rails / "app/controllers/quotes_controller.rb"
        action.write_text(action.read_text().replace("params[:units]", "params[:n]"))
        self.handler = self.go / "internal/transport/handler.go"

    def run_pair(self, read):
        self.handler.write_text(
            self.handler.read_text().replace('r.PathValue("size")', read)
        )
        report, _, _ = follow(self.rails, self.go, ["/quotes/1"], probe_query="n")
        self.assertEqual(len(report["endpoints"]), 13)
        self.assertNotIn("unknown", report["http_counts"])
        return {row["endpoint"].partition("?")[2]: row for row in report["endpoints"]}

    def test_first_and_last(self):
        rows = self.run_pair('r.URL.Query().Get("n")')
        self.assertEqual(
            {
                name: row["http_changes"]
                for name, row in rows.items()
                if row["http_result"] == "different"
            },
            {"n=3&n=7": ["body"], "n=7&n=3": ["body"], "n=3x": ["status", "body"]},
        )
        self.assertEqual(
            {key for key, row in rows.items() if row["query"]["reads"] == "different"},
            {"", "n=3&n=7", "n=7&n=3"},
        )
        for name, chosen in [
            ("n=3&n=7", ["7", "3"]),
            ("n=7&n=3", ["3", "7"]),
            ("n=3&n=3", ["3", "3"]),
        ]:
            for side, value in zip(rows[name]["execution"], chosen, strict=True):
                token = "s:" + hashlib.sha256(value.encode()).hexdigest()
                self.assertIn(
                    {"op": "read", "key": "n", "value": token}, side["observations"]
                )
        for key, reason in [("n=3x", "syntax"), ("n=2147483648", "range")]:
            rails, go = rows[key]["execution"]
            self.assertIn(
                ("to_i", "n:" + key[2:].rstrip("x")),
                [(e["op"], e["value"]) for e in rails["observations"]],
            )
            self.assertIn(
                ("ParseInt", reason),
                [(e["op"], e.get("error")) for e in go["observations"]],
            )

    def test_application_selects_last(self):
        with self.handler.open("a") as out:
            out.write("""
func last(r *http.Request) string {
    values := r.URL.Query()["n"]
    if len(values) == 0 { return "" }
    return values[len(values)-1]
}
""")
        rows = self.run_pair("last(r)")
        self.assertEqual(
            {key for key, row in rows.items() if row["http_result"] == "different"},
            {"n=3x"},
        )
        self.assertEqual(rows["n=3&n=7"]["query"]["reads"], "unknown")
