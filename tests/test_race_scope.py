"""Only a recorded successful operation may explain a changed service target."""

import unittest

from equivalence.race_scope import observed


def redis(command, args, result):
    call = {"db": 0, "command": command, "args": ["key", *args], "result": result}
    return observed("redis", [call], ["key"])


class RaceScope(unittest.TestCase):
    def test_incomplete_redis_writes_are_not_evidence(self):
        for command, args, reply in (
            ("SET", [], "OK"),
            ("SET", [None], "OK"),
            ("SET", ["a", "NX", "XX"], "OK"),
            ("SET", ["a", "GET", "GET"], "a"),
            ("SET", ["a"], None),
            ("SET", ["a", "NX"], False),
            ("MSET", ["a"], None),
            ("HSET", ["field"], 1),
            ("HSET", ["field", "1", "extra"], 1),
            ("INCR", ["extra"], 1),
            ("INCRBY", [], 1),
            ("INCR", [], True),
            ("ZADD", ["NX", "1"], 1),
            ("LPOP", [], True),
        ):
            with (
                self.subTest(command=command, args=args),
                self.assertRaises(ValueError),
            ):
                redis(command, args, reply)

    def test_conditional_set_get_returns_the_old_value(self):
        for options, reply, changed in (
            ([], "OK", True),
            (["NX"], None, False),
            (["XX"], None, False),
            (["NX"], "OK", True),
            (["XX"], "OK", True),
            (["NX", "GET"], "old", False),
            (["NX", "GET"], None, True),
            (["XX", "GET"], {"hex": "ff"}, True),
            (["GET", "XX"], None, False),
            (["GET"], None, True),
        ):
            with self.subTest(options=options, reply=reply):
                self.assertEqual(
                    redis("SET", ["value", *options], reply),
                    ({"key"}, {"key"} if changed else set()),
                )

    def test_zero_can_mean_a_replacement_or_a_noop(self):
        for command, args, reply, changed in (
            ("DEL", [], 0, False),
            ("GETDEL", [], None, False),
            ("GETSET", ["old"], None, True),
            ("LPOP", ["1"], [], False),
            ("LPOP", [], "", True),
            ("LPOP", ["1"], ["value"], True),
            ("SADD", ["member"], 0, False),
            ("HSET", ["field", "a"], 0, True),
            ("INCR", [], 0, True),
            ("ZADD", ["1", "NX"], 0, True),
            ("ZADD", ["NX", "1", "member"], 0, False),
            ("ZADD", ["CH", "1", "member"], 0, False),
            ("ZADD", ["INCR", "1", "member"], 0.0, True),
        ):
            with self.subTest(command=command, args=args):
                self.assertEqual(
                    redis(command, args, reply),
                    ({"key"}, {"key"} if changed else set()),
                )

    def test_saved_conditional_write_requires_a_matching_successful_read(self):
        targets = ["items/1", "items/2"]
        path = "/items/_doc/1"
        read = {
            "method": "GET",
            "path": path,
            "body": None,
            "status": 200,
            "result": {"found": True, "_source": {}},
        }
        write = {
            "method": "PUT",
            "path": path + "?if_primary_term=observed&if_seq_no=observed",
            "body": {"n": 1},
            "status": 200,
            "result": {"result": "updated"},
        }
        self.assertEqual(
            observed("search", [read, write], targets), ({"items/1"}, {"items/1"})
        )
        missing = dict(read, status=404, result={"found": False})
        for calls in (
            [write],
            [write, read],
            [dict(read, path="/items/_doc/2"), write],
            [read, missing, write],
            [read, dict(write, path=path + "?if_seq_no=observed")],
            [read, dict(write, path=path + "?if_primary_term=1&if_seq_no=1")],
        ):
            with self.subTest(calls=calls), self.assertRaises(ValueError):
                observed("search", calls, targets)
