"""Only complete, independent fixture snapshots can establish an outcome."""

import json
import unittest
from io import BytesIO
from unittest.mock import patch

from equivalence.service_state import snapshot, valid_snapshot, valid_targets


class ServiceState(unittest.TestCase):
    def test_validate_before_connecting(self):
        with (
            patch("equivalence.service_state.HTTPConnection") as http,
            patch("equivalence.service_state.socket.create_connection") as redis,
        ):
            for target in (
                "Index/1",
                "_all/1",
                ".hidden/1",
                "docs/..",
                "docs/*",
                "a/b/c",
                "docs/a?x",
                "docs/%2F",
            ):
                with self.assertRaises(ValueError):
                    snapshot({"search": 9}, {"search": [target]})
            for names in ([], [" "], ["a\n"], ["a", "a"], ["b", "a"], ["x" * 513]):
                self.assertFalse(valid_targets({"redis": names}))
            for ports in (
                {"redis": True},
                {"redis": 0},
                {"redis": 65536},
                {"search": 1},
            ):
                with self.assertRaises(ValueError):
                    snapshot(ports, {"redis": ["key"]})
            with self.assertRaises(ValueError):
                snapshot({"redis": 1, "search": 1}, {"redis": ["k"], "search": ["i/1"]})
            http.assert_not_called()
            redis.assert_not_called()

    def read_redis(self, data):
        with patch("equivalence.service_state.socket.create_connection") as connect:
            client = connect.return_value.__enter__.return_value
            client.makefile.return_value = BytesIO(data)
            return snapshot({"redis": 7001}, {"redis": ["counter"]})["redis"]["counter"]

    def test_redis_values_are_typed_and_ordered(self):
        self.assertIsNone(self.read_redis(b"+none\r\n:-2\r\n"))
        self.assertEqual(self.read_redis(b"+string\r\n:-1\r\n$0\r\n\r\n"), "")
        self.assertEqual(
            self.read_redis(b"+string\r\n:-1\r\n$1\r\n\xff\r\n"), {"hex": "ff"}
        )
        data = b":-1\r\n*4\r\n$1\r\nb\r\n$1\r\n3\r\n$1\r\na\r\n$1\r\n4\r\n"
        for kind in ("hash", "zset"):
            self.assertEqual(
                self.read_redis(f"+{kind}\r\n".encode() + data),
                {kind: [["a", "4"], ["b", "3"]]},
            )
        self.assertEqual(
            self.read_redis(b"+set\r\n" + data), {"set": ["3", "4", "a", "b"]}
        )
        self.assertEqual(
            self.read_redis(b"+list\r\n" + data), {"list": ["b", "3", "a", "4"]}
        )

    def test_unstable_and_unreadable_keys_are_not_absent(self):
        for data in (
            b"-ERR\r\n",
            b"+none\r\n:-1\r\n",
            b"+string\r\n:1\r\n$1\r\nx\r\n",
            b"+string\r\n:-1\r\n$-1\r\n",
            b"+string\r\n:-1\r\n$2\r\na",
            b"+hash\r\n:-1\r\n*2\r\n$1\r\nx\r\n-ERR\r\n",
            b"+list\r\n:-1\r\n*0\r\n",
            b"+stream\r\n:-1\r\n",
        ):
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.read_redis(data)

    def read_doc(self, status, data, remaining=0):
        with patch("equivalence.service_state.HTTPConnection") as http:
            conn = http.return_value
            reply = conn.getresponse.return_value
            reply.status, reply.length = status, remaining
            reply.read.return_value = json.dumps(data).encode()
            result = snapshot({"search": 7002}, {"search": ["reports/2"]})
            conn.request.assert_called_once_with("GET", "/reports/_doc/2?realtime=true")
            return result["search"]["reports/2"]

    def test_document_identity_and_missing_index(self):
        identity = {"_index": "reports", "_id": "2"}
        absent = identity | {"found": False}
        fields = {"n": [True, 2, "2", 2.5, None]}
        found = identity | {"found": True, "_source": fields}
        self.assertIsNone(self.read_doc(404, absent))
        self.assertEqual(self.read_doc(200, found | {"_version": 93}), fields)
        for code, data in (
            (404, {"error": "missing index"}),
            (404, absent | {"error": {}}),
            (404, found),
            (404, absent | {"_source": {}}),
            (200, found | {"timed_out": True}),
            (200, found | {"_shards": {"failed": 1}}),
            (200, absent),
            (200, found | {"_id": "3"}),
            (200, found | {"_index": "elsewhere"}),
            (200, found | {"_source": None}),
            (200, found | {"_source": {"n": float("inf")}}),
            (503, found),
        ):
            with self.subTest(code=code, data=data), self.assertRaises(ValueError):
                self.read_doc(code, data)
        with self.assertRaises(ValueError):
            self.read_doc(200, found, 1)

    def test_reject_incomplete_saved_snapshots(self):
        self.assertFalse(valid_snapshot("search", ["docs/1"], {}))
        self.assertFalse(
            valid_snapshot("search", ["docs/1"], {"docs/1": {"n": float("nan")}})
        )
        self.assertFalse(valid_snapshot("redis", ["k"], {"k": "ok", "extra": "0"}))
        for value in (
            1,
            [],
            {},
            {"hex": "61"},
            {"list": []},
            {"set": ["a", "a"]},
            {"hash": [["a", "t"], ["a", "v"]]},
            {"zset": [["x", "inf"]]},
        ):
            self.assertFalse(valid_snapshot("redis", ["k"], {"k": value}))
