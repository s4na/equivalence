"""Exercise the local request protocol independently of any database."""

import json
import sys
import unittest

from equivalence.driver import driver
from equivalence.model import Unsupported


def command(program):
    return [sys.executable, "-I", "-c", program]


class DriverTests(unittest.TestCase):
    def test_multiple_dispatches_share_the_process(self):
        program = (
            "import json, sys\n"
            "for index, line in enumerate(sys.stdin):\n"
            "    print(json.dumps([index, json.loads(line)]), flush=True)\n"
        )
        with driver(command(program)) as send:
            self.assertEqual(send({"key": "one\ntwo"}), [0, {"key": "one\ntwo"}])
            self.assertEqual(send({"key": 2}), [1, {"key": 2}])

    def test_reply_errors_keep_their_exception_types(self):
        for program, error in [
            ("input()", ValueError),
            ("input(); print('!')", json.JSONDecodeError),
            ("""input(); print('{"key": 1, "key": 2}')""", Unsupported),
        ]:
            with (
                self.subTest(program=program),
                self.assertRaises(error),
                driver(command(program)) as send,
            ):
                send({})

    def test_exit_checks_reject_extra_replies_and_nonzero_status(self):
        for finish in ["print('{}')", "raise SystemExit(1)"]:
            args = command(f"input(); print('{{}}', flush=True); {finish}")
            with (
                self.subTest(finish=finish),
                self.assertRaisesRegex(
                    ValueError, "test driver failed or returned extra data"
                ),
                driver(args) as send,
            ):
                self.assertEqual(send({}), {})
