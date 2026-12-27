import json
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from equivalence.cli import main
from equivalence.runtime import observations, replay


class Runtime(unittest.TestCase):
    def server(self, body):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_port

    def test_local_get(self):
        report = {
            "endpoints": [{"endpoint": "GET /scale/:n", "probes": [{"path2": 3}]}]
        }
        replay(report, [self.server(b"alpha"), self.server(b"beta")])
        self.assertEqual(
            report["endpoints"][0]["http"],
            [{"status": "match", "headers": "match", "body": "different"}],
        )
        self.assertNotIn("alpha", json.dumps(report))

    def test_exact_trace_decimals(self):
        with TemporaryDirectory() as folder:
            a, b = Path(folder) / "a", Path(folder) / "b"

            def trace(value):
                return '{"example":{"mysql":[{"value":' + value + "}]}}"

            a.write_text(trace("9007199254740992.0"))
            args = ["traces", "--left", str(a), "--right", str(b)]
            for number, code in (
                ("9007199254740993.0", 1),
                ("9007199254740992.00", 0),
                ("9007199254740992", 1),
            ):
                b.write_text(trace(number))
                self.assertEqual(main(args), code)

    def test_traces(self):
        a = {"sample": {"mysql": [True], "redis": [], "visual": "a", "search": None}}
        b = {"sample": {"mysql": [1], "redis": [], "visual": "b"}}
        rows = observations(a, b)
        self.assertEqual(
            rows[0]["layers"],
            {
                "mysql": "different",
                "redis": "match",
                "visual": "different",
                "search": "unknown",
            },
        )
        self.assertNotIn("sample", json.dumps(rows))

    def test_sqlite_traces(self):
        with TemporaryDirectory() as folder:
            a, b = Path(folder) / "a", Path(folder) / "b"
            left = {"http": 200, "sqlite": [{"value": 1}]}
            a.write_text(json.dumps({"sample": left}))
            args = ["traces", "--left", str(a), "--right", str(b)]
            for i, (right, result, code) in enumerate(
                (
                    (left, "match", 0),
                    ({"http": 200, "sqlite": [{"value": 2}]}, "different", 1),
                    ({"http": 200, "sqlite": [{"value": True}]}, "different", 1),
                    ({"http": 200, "sqlite": [{"value": 1.0}]}, "different", 1),
                    ({"http": 200, "sqlite": None}, "unknown", 2),
                    ({"http": 200}, "unknown", 2),
                )
            ):
                with self.subTest(right=right):
                    b.write_text(json.dumps({"sample": right}))
                    report = Path(folder) / f"report-{i}.json"
                    self.assertEqual(main([*args, "--json", str(report)]), code)
                    self.assertEqual(
                        json.loads(report.read_text())["counts"],
                        {"http": {"match": 1}, "sqlite": {result: 1}},
                    )
        trace = {"sample": {"sqlite": []}}
        self.assertEqual(observations(trace, trace)[0]["layers"], {"sqlite": "match"})

    def test_unsupported_trace_layers(self):
        with TemporaryDirectory() as folder:
            a, b = Path(folder) / "a", Path(folder) / "b"
            args = ["traces", "--left", str(a), "--right", str(b)]
            left = {"sample": {"http": 200, "extra": [1]}}
            right = {"sample": {"http": 200, "extra": [1], "private": "value"}}
            a.write_text(json.dumps(left))
            b.write_text(json.dumps(right))
            self.assertEqual(main(args), 2)
            self.assertEqual(
                observations(left, right),
                [{"case": 1, "layers": {"http": "match", "unsupported": "unknown"}}],
            )
            left["sample"]["http"] = 404
            left["other"] = {"extra": []}
            a.write_text(json.dumps(left))
            self.assertEqual(main(args), 1)

    def test_pixels(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from equivalence.runtime import pixels

        try:
            from PIL import Image
        except ImportError:
            self.skipTest("optional visual dependency")
        with TemporaryDirectory() as folder:
            a, b = Path(folder) / "a.png", Path(folder) / "b.png"
            im = Image.new("RGBA", (3, 2), "blue")
            im.save(a)
            im.putpixel((0, 0), (255, 0, 0, 255))
            im.save(b)
            self.assertEqual(
                pixels(a, b), {"result": "different", "pixels": 6, "changed": 1}
            )
            self.assertEqual(pixels(a, a)["result"], "match")
