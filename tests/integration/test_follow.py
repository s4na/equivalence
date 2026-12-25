"""Exercise HTTP response handling in the packaged Go probe."""

import shutil
import tempfile
import unittest
from pathlib import Path

from equivalence.execute import go_run

APPS = Path(__file__).resolve().parents[1] / "apps"


class EndpointTrace(unittest.TestCase):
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
