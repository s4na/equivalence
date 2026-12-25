"""Use the installed probes with real dispatch and no supplied graphs."""

import shutil
import tempfile
import unittest
from pathlib import Path

from equivalence.execute import go_run
from equivalence.follow import follow

APPS = Path(__file__).resolve().parents[1] / "apps"


class EndpointTrace(unittest.TestCase):
    def test_paths(self):
        report, rails, go = follow(
            APPS / "rails",
            APPS / "go",
            ["/quotes/:units", "/availability/{units}"],
            values=["3", "0"],
        )
        rows = report["endpoints"]
        self.assertEqual(len(rows), 4)
        for row in rows:
            self.assertEqual(row["http_changes"], [])
            for side in row["execution"]:
                self.assertEqual(side["service_counts"], {})
                self.assertNotIn("partial_capture", side["limits"])
                self.assertEqual(
                    side["http"]["status"],
                    422 if row["endpoint"] == "GET /quotes/0" else 200,
                )
        valid = next(r for r in rows if r["endpoint"] == "GET /quotes/3")
        for label, side, graph in zip(
            ("units", "size"), valid["execution"], (rails, go), strict=True
        ):
            trail = side["paths"][f"input.{label} → http.200"]
            self.assertGreater(len(trail), 2)
            self.assertEqual(
                graph["graphs"][valid["endpoint"]]["nodes"][trail[-1]]["kind"],
                "response",
            )

    def test_host_and_committed_length(self):
        with tempfile.TemporaryDirectory() as folder:
            root = shutil.copytree(APPS / "go", Path(folder) / "module")
            handler = root / "internal/transport/handler.go"
            handler.write_text(
                handler.read_text()
                .replace('"encoding/json"', '"encoding/json"; "io"')
                .replace(
                    "n, err :=",
                    """
                if r.Host != "localhost" { panic("unexpected host") }
                w.Header().Set("Content-Length","2")
                if r.PathValue("size")=="3" { w.WriteHeader(200) }
                io.WriteString(w, "a")
                w.Header().Set("Content-Length","20")
                if _,err := w.Write([]byte("bc"));err != http.ErrContentLength {panic("bytes accepted")}
                if _,err := io.WriteString(w,"d");err != http.ErrContentLength {panic("string accepted")}
                return
                n, err :=""",
                )
            )
            records = go_run(root, ["/quotes/3", "/quotes/0"])
            self.assertEqual([r["body"] for r in records], ["YQ==", "YQ=="])

    def test_bodyless(self):
        with tempfile.TemporaryDirectory() as folder:
            root = shutil.copytree(APPS / "go", Path(folder) / "module")
            handler = root / "internal/transport/handler.go"
            before = handler.read_text()
            handler.write_text(
                before.replace('"encoding/json"', '"encoding/json"; "io"').replace(
                    "n, err :=",
                    """
                if r.PathValue("size") == "3" { w.WriteHeader(204) } else { w.WriteHeader(304) }
                if _,err := io.WriteString(w,"hidden");err != http.ErrBodyNotAllowed { panic("string accepted") }
                if _,err := w.Write([]byte("hidden"));err != http.ErrBodyNotAllowed { panic("bytes accepted") }
                n, err :=""",
                )
            )
            records = go_run(root, ["/quotes/3", "/quotes/0"])
            self.assertEqual([r["status"] for r in records], [204, 304])
            self.assertFalse(any(r["body"] for r in records))

    def test_early_hints(self):
        with tempfile.TemporaryDirectory() as folder:
            root = shutil.copytree(APPS / "go", Path(folder) / "module")
            handler = root / "internal/transport/handler.go"
            before = handler.read_text()
            changed = before.replace("n, err :=", "w.WriteHeader(103); n, err :=")
            self.assertNotEqual(before, changed)
            handler.write_text(changed)
            report, _, _ = follow(APPS / "rails", root, ["/quotes/3", "/quotes/0"])
            for row in report["endpoints"]:
                self.assertEqual(row["http_changes"], [])

    def test_changed_response(self):
        with tempfile.TemporaryDirectory() as folder:
            root = shutil.copytree(APPS / "go", Path(folder) / "module")
            source = root / "internal/domain/parcel.go"
            changed = source.read_text().replace("units*3 + 6", "units*3 + 7")
            source.write_text(changed)
            report, _, _ = follow(APPS / "rails", root, ["/quotes/3", "/quotes/0"])
            self.assertEqual(
                {r["endpoint"]: r["http_changes"] for r in report["endpoints"]},
                {"GET /quotes/3": ["body"], "GET /quotes/0": []},
            )
            self.assertEqual(source.read_text(), changed)
            self.assertEqual(list(root.glob("eqwork*")), [])
