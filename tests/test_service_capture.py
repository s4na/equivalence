"""Exercise complete wire exchanges against local protocol fixtures."""

import json
import socket
import threading
import unittest
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler
from socketserver import StreamRequestHandler, ThreadingTCPServer
from urllib.parse import urlsplit

from equivalence.services import service_capture


def frame(*parts):
    return f"*{len(parts)}\r\n".encode() + b"".join(
        f"${len(part)}\r\n".encode() + part + b"\r\n" for part in parts
    )


class RedisPeer(StreamRequestHandler):
    def handle(self):
        for expected, response in self.server.script:
            data = self.rfile.read(len(expected))
            if not data:
                break
            self.server.seen.append(data)
            self.wfile.write(response)


class SearchPeer(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.seen.append((self.path, json.loads(body)))
        self.server.content_type = self.headers["Content-Type"]
        response = self.server.script.pop(0)
        self.send_response(200)
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)


class CaptureTests(unittest.TestCase):
    def peer(self, handler, script):
        server = ThreadingTCPServer(("127.0.0.1", 0), handler)
        server.daemon_threads = True
        server.script, server.seen = script, []
        thread = threading.Thread(
            target=server.serve_forever, args=(0.05,), daemon=True
        )
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 1)
        self.addCleanup(server.shutdown)
        return server

    def redis_runner(self, script):
        peer = self.peer(RedisPeer, script)
        capture = self.enterContext(service_capture(redis_port=peer.server_address[1]))
        url = urlsplit(capture.env["EQUIV_REDIS_URL"])
        sock = self.enterContext(socket.create_connection((url.hostname, url.port), 2))
        reply = self.enterContext(sock.makefile("rb"))

        def run(steps):
            capture.begin()
            sock.sendall(b"".join(request for request, _ in steps))
            expected = b"".join(response for _, response in steps)
            self.assertEqual(reply.read(len(expected)), expected)
            return capture.end()

        return peer, run

    def test_redis_pipelines_database_and_expiration(self):
        script = [
            (frame(b"HELLO", b"3"), b"%1\r\n+proto\r\n:3\r\n"),
            (frame(b"CLIENT", b"SETINFO", b"LIB-NAME", b"probe"), b"-ERR unknown\r\n"),
            (frame(b"SELECT", b"2"), b"+OK\r\n"),
            (frame(b"PING"), b"+PONG\r\n"),
            (frame(b"GET", b"key"), b"_\r\n"),
            (frame(b"SETEX", b"key", b"60", b"\xff"), b"+OK\r\n"),
            (frame(b"SET", b"key", b"\xff", b"px", b"60000"), b"+OK\r\n"),
            (frame(b"GET", b"key"), b"$1\r\n\xff\r\n"),
            (frame(b"GET", b"key"), b"-ERR incomplete\r\n"),
        ]
        peer, run = self.redis_runner(script)
        first = run(script[:6])
        second = run(script[6:8])
        self.assertEqual(first["issues"], {})
        self.assertEqual(second["issues"], {})
        miss, write = first["redis"]["calls"]
        equivalent, hit = second["redis"]["calls"]
        self.assertEqual(
            miss, {"db": 2, "command": "GET", "args": ["key"], "result": None}
        )
        self.assertEqual(write, equivalent)
        self.assertEqual(
            write,
            {
                "db": 2,
                "command": "SET",
                "args": ["key", {"hex": "ff"}],
                "ttl_ms": 60000,
                "result": "OK",
            },
        )
        self.assertEqual(hit, {**miss, "result": {"hex": "ff"}})
        self.assertIn("redis", run(script[8:])["issues"])
        self.assertEqual(peer.seen, [request for request, _ in script])

    def test_redis_scores_and_hashes_across_protocol_versions(self):
        score = frame(b"ZSCORE", b"rank", b"z")
        ranked = frame(b"ZRANGE", b"rank", b"0", b"-1", b"WITHSCORES")
        fields = frame(b"HGETALL", b"entry")
        resp2 = [
            (score, b"$4\r\n1.25\r\n"),
            (ranked, frame(b"z", b"1.25", b"a", b"2")),
            (fields, frame(b"name", b"x", b"age", b"8")),
        ]
        resp3 = [
            (frame(b"HELLO", b"3"), b"%1\r\n+proto\r\n:3\r\n"),
            (score, b",1.25\r\n"),
            (ranked, b"*2\r\n*2\r\n$1\r\nz\r\n,1.25\r\n*2\r\n$1\r\na\r\n,2.0\r\n"),
            (fields, b"%2\r\n$3\r\nage\r\n$1\r\n8\r\n$4\r\nname\r\n$1\r\nx\r\n"),
        ]
        _, run = self.redis_runner(resp2 + resp3)
        first = run(resp2)
        self.assertEqual(first["issues"], {})
        self.assertEqual(first, run(resp3))
        self.assertEqual(
            [call["result"] for call in first["redis"]["calls"]],
            [1.25, [["z", 1.25], ["a", 2.0]], [["age", "8"], ["name", "x"]]],
        )

    def test_invalid_scores_or_incomplete_pairs_are_not_evidence(self):
        for request, reply in [
            (frame(b"ZSCORE", b"rank", b"a"), b",nan\r\n"),
            (frame(b"ZRANGE", b"rank", b"0", b"-1", b"WITHSCORES"), frame(b"a")),
        ]:
            peer = self.peer(RedisPeer, [(request, reply)])
            with service_capture(redis_port=peer.server_address[1]) as capture:
                url = urlsplit(capture.env["EQUIV_REDIS_URL"])
                capture.begin()
                with socket.create_connection((url.hostname, url.port), 2) as conn:
                    conn.sendall(request)
                    self.assertEqual(conn.recv(1), b"")
                self.assertIn("redis", capture.end(allow_idle=True)["issues"])

    def test_search_query_order_is_normalized_for_comparison_only(self):
        paths = [
            "/books/_search?size=1&sort=title&sort=author",
            "/books/_search?sort=title&size=1&sort=author",
            "/books/_search?sort=author&sort=title&size=1",
        ]
        peer = self.peer(SearchPeer, [b"{}"] * len(paths))
        capture = self.enterContext(service_capture(search_port=peer.server_address[1]))
        url = urlsplit(capture.env["EQUIV_SEARCH_URL"])
        client = HTTPConnection(url.hostname, url.port, timeout=2)
        self.addCleanup(client.close)
        content_type = "application/json; charset=UTF-8"
        capture.begin()
        for path in paths:
            client.request("POST", path, b"{}", {"Content-Type": content_type})
            self.assertEqual(client.getresponse().read(), b"{}")
        trace = capture.end()
        self.assertEqual(trace["issues"], {})
        first, second, reversed_values = trace["search"]["calls"]
        self.assertEqual(first, second)
        self.assertNotEqual(first, reversed_values)
        self.assertEqual(peer.seen, [(path, {}) for path in paths])
        self.assertEqual(peer.content_type, content_type)

    def test_search_preserves_order_and_does_not_change_the_reply(self):
        responses = [
            b'{"took":3,"hits":{"hits":[{"_id":"b"},{"_id":"a"}]}}',
            b'{"took":5,"hits":{"hits":[]}}',
            b'{"timed_out":true}',
        ]
        peer = self.peer(SearchPeer, responses.copy())
        capture = self.enterContext(service_capture(search_port=peer.server_address[1]))
        url = urlsplit(capture.env["EQUIV_SEARCH_URL"])
        client = HTTPConnection(url.hostname, url.port, timeout=2)
        self.addCleanup(client.close)
        path = "/books/_search?size=2"
        query = {"sort": [{"price": "desc"}, {"id": "asc"}]}
        capture.begin()
        for response, body in zip(responses[:2], [query, {}], strict=True):
            client.request("POST", path, json.dumps(body))
            self.assertEqual(client.getresponse().read(), response)
        trace = capture.end()
        self.assertEqual(trace["issues"], {})
        first, second = trace["search"]["calls"]
        self.assertEqual(
            first,
            {
                "method": "POST",
                "path": path,
                "body": query,
                "status": 200,
                "result": {"hits": {"hits": [{"_id": "b"}, {"_id": "a"}]}},
            },
        )
        self.assertEqual(second["body"], {})
        self.assertEqual(peer.seen, [(path, query), (path, {})])
        capture.begin()
        client.request("POST", path, b"{}")
        self.assertEqual(client.getresponse().read(), responses[-1])
        self.assertIn("search", capture.end()["issues"])

    def test_require_observations_and_refuse_credentials(self):
        peer = self.peer(SearchPeer, [])
        capture = self.enterContext(service_capture(search_port=peer.server_address[1]))
        capture.begin()
        self.assertIn("search", capture.end()["issues"])
        url = urlsplit(capture.env["EQUIV_SEARCH_URL"])
        client = HTTPConnection(url.hostname, url.port, timeout=2)
        self.addCleanup(client.close)
        for path, headers in [
            ("/_search", {"Authorization": "unsupported"}),
            ("/_search?%74oken=private", {}),
            ("/_search", {"Content-Type": "text/plain"}),
        ]:
            with self.subTest(path=path, headers=headers):
                capture.begin()
                client.request("POST", path, b"{}", headers)
                self.assertEqual(client.getresponse().status, 502)
                client.close()
                result = capture.end()
                self.assertIn("search", result["issues"])
                self.assertEqual(result["search"]["calls"], [])
                self.assertNotIn("private", json.dumps(result))
        self.assertEqual(peer.seen, [])

    def test_idle_segments_still_report_connection_failures(self):
        # The upstream closes after receiving a request but before replying.
        class BrokenPeer(StreamRequestHandler):
            def handle(self):
                self.rfile.read(1)

        port = self.peer(BrokenPeer, []).server_address[1]
        with service_capture(redis_port=port, search_port=port) as capture:
            capture.begin()
            self.assertEqual(capture.end(allow_idle=True)["issues"], {})
            capture.begin()
            url = urlsplit(capture.env["EQUIV_REDIS_URL"])
            with socket.create_connection((url.hostname, url.port), 2) as conn:
                conn.sendall(frame(b"GET", b"key"))
                self.assertEqual(conn.recv(1), b"")
            url = urlsplit(capture.env["EQUIV_SEARCH_URL"])
            client = HTTPConnection(url.hostname, url.port, timeout=2)
            self.addCleanup(client.close)
            client.request("POST", "/_search", b"{}")
            self.assertEqual(client.getresponse().status, 502)
            self.assertEqual(
                set(capture.end(allow_idle=True)["issues"]), {"redis", "search"}
            )

    def test_only_explicit_loopback_ports(self):
        for invalid in ("example.invalid", True, 0, 65536):
            with self.assertRaises(ValueError), service_capture(redis_port=invalid):
                self.fail("accepted an invalid port")
