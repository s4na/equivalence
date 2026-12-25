"""Verify SQL positions at the synchronous service boundary."""

import os
import shutil
import socket
import subprocess
import unittest
from pathlib import Path

from equivalence.services import service_capture


def mark(capture, line):
    host, port = capture.env["EQUIV_SQL_EVENTS"].split(":")
    with socket.create_connection((host, int(port)), timeout=2) as conn:
        conn.sendall(line)
        with conn.makefile("rb") as reply:
            return reply.readline(4)


class TimelineTests(unittest.TestCase):
    def test_markers_are_opt_in_and_restart_per_segment(self):
        with service_capture() as capture:
            self.assertNotIn("EQUIV_SQL_EVENTS", capture.env)
            capture.begin()
            self.assertNotIn("timeline", capture.end())
        with service_capture(timeline=True) as capture:
            for size in (2, 0, 1):
                capture.begin()
                for index in range(size):
                    self.assertEqual(mark(capture, f"SQL {index}\n".encode()), b"OK\n")
                self.assertEqual(
                    capture.end(),
                    {"timeline": {"events": ["mysql"] * size}, "issues": {}},
                )

    def test_malformed_repeated_or_missing_position_is_not_acknowledged(self):
        with service_capture(timeline=True) as capture:
            for invalid in (b"SQL 0\n", b"SQL 2\n", b"invalid\n"):
                capture.begin()
                self.assertEqual(mark(capture, b"SQL 0\n"), b"OK\n")
                self.assertEqual(mark(capture, invalid), b"")
                trace = capture.end()
                self.assertIn("timeline", trace["issues"])
                self.assertEqual(trace["timeline"]["events"], ["mysql"])

    def test_overlapping_calls_do_not_establish_order(self):
        with service_capture(redis_port=1, timeline=True) as capture:
            capture.begin()
            with capture.observe("redis") as call:
                self.assertEqual(mark(capture, b"SQL 0\n"), b"OK\n")
                call["command"] = "DEL"
            trace = capture.end()
            self.assertIn("timeline", trace["issues"])
            self.assertEqual(trace["redis"]["calls"], [{"command": "DEL"}])

    @unittest.skipUnless(shutil.which("ruby"), "Ruby required for the Rails probe")
    def test_rails_notifications_use_only_recorded_positions(self):
        probe = (
            Path(__file__).parents[1] / "src/equivalence/native/mysql/active_record.rb"
        )
        script = """
            trace = Equivalence::SQLTrace.new
            event = Struct.new(:payload)
            trace.record(event.new({cached: true}))
            trace.record(event.new({name: 'SCHEMA'}))
            %w[BEGIN COMMIT BEGIN ROLLBACK].each do |sql|
              trace.record(event.new({sql: sql}))
            end
            abort if trace.statements.any? { |s| s[:error] }
            # Reusing index zero in this same scope gets no acknowledgement.
            second = Equivalence::SQLTrace.new
            second.record(event.new({sql: 'BEGIN'}))
            abort unless second.statements.first[:error]
        """
        with service_capture(timeline=True) as capture:
            capture.begin()
            subprocess.run(
                ["ruby", "-r", str(probe), "-e", script],
                env={**os.environ, **capture.env},
                timeout=10,
                check=True,
            )
            trace = capture.end()
            self.assertEqual(trace["timeline"]["events"], ["mysql"] * 4)
            self.assertIn("timeline", trace["issues"])
