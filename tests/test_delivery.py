"""Delivery evidence must be attributable to one completed receiver window."""

import json
import shlex
import smtplib
import socket
import sys
import unittest
from email.message import EmailMessage
from http.client import HTTPConnection
from unittest.mock import patch
from urllib.parse import urlsplit

from equivalence.delivery import (
    classify,
    compare_receipts,
    receiver,
    run_deliveries,
    valid,
    validate,
)
from equivalence.model import Unsupported

HOOK = {"channel": "http", "path": "/notice?q=one", "body": "sample"}
MAIL = {
    "channel": "smtp",
    "from": "sender@example.invalid",
    "to": ["one@example.invalid", "two@example.invalid"],
    "subject": "Résumé",
    "body": "sample\n.line two",
}


def post(sink, event):
    addr = urlsplit(sink.env["EQUIV_HTTP_URL"])
    conn = HTTPConnection(addr.hostname, addr.port, timeout=3)
    try:
        conn.request("POST", event["path"], body=event["body"].encode())
        return conn.getresponse().status
    finally:
        conn.close()


def mail(sink, event, *, multipart=False):
    msg = EmailMessage()
    msg["Subject"] = event["subject"]
    msg.set_content(event["body"])
    if multipart:
        msg.add_alternative("<p>hello</p>", subtype="html")
    with smtplib.SMTP(
        sink.env["EQUIV_SMTP_HOST"],
        int(sink.env["EQUIV_SMTP_PORT"]),
        local_hostname="localhost",
        timeout=3,
    ) as client:
        client.send_message(msg, event["from"], event["to"])


def controls(sink, *, early=False):
    sender = "probe@example.invalid"
    token = sink.env["EQUIV_DELIVERY_TOKEN"]
    post(sink, {"path": "/_equiv/" + token, "body": ""})
    if early:
        post(sink, HOOK)
    mail(sink, {"from": sender, "to": [sender], "subject": token, "body": "probe"})
    return {"token": token, "completed": True}


class Delivery(unittest.TestCase):
    def test_multiset_requires_complete_absence_but_keeps_excess(self):
        self.assertEqual(classify([], [], False), "unknown")
        self.assertEqual(classify([], [], True), "match")
        self.assertEqual(classify(["a"], [], False), "unknown")
        self.assertEqual(classify(["a"], [], True), "different")
        self.assertEqual(classify(["a"], ["a", "a"], False), "different")
        self.assertEqual(classify(["a", "a"], ["a"], True), "different")
        self.assertEqual(classify(["a", "b"], ["b", "a"], True), "match")

    def test_concrete_recipients_payload_and_path(self):
        with receiver([MAIL, HOOK]) as sink:
            ack = controls(sink)
            self.assertEqual(post(sink, HOOK), 204)
            mail(sink, {**MAIL, "to": MAIL["to"][::-1]})
            sink.seal(ack)
            with self.assertRaises(Unsupported):
                sink.report()
        result = sink.report()
        self.assertTrue(valid(result))
        self.assertEqual(result["result"], "match")
        self.assertEqual(result["controls"], ["http", "smtp"])
        self.assertNotIn("sample", json.dumps(result))
        self.assertNotIn("@example.invalid", json.dumps(result))
        self.assertNotIn(ack["token"], json.dumps(result))
        for event, change in (
            (HOOK, {"body": "Sample"}),
            (HOOK, {"path": "/notice?q=two"}),
            (MAIL, {"body": "sample\n.line two\n\n"}),
            (MAIL, {"from": "other@example.invalid"}),
            (MAIL, {"to": MAIL["to"] * 2}),
            (MAIL, {"subject": "Resume"}),
        ):
            self.assertNotEqual(validate([event]), validate([{**event, **change}]))

    def test_unknown_if_control_or_ack_invalid(self):
        with receiver([]) as sink:
            sink.seal({"token": sink.env["EQUIV_DELIVERY_TOKEN"], "completed": True})
        self.assertEqual(sink.report()["result"], "unknown")
        for change in ({"completed": 1}, {"token": "wrong"}, {"receipts": []}):
            with receiver([]) as sink:
                sink.seal({**controls(sink), **change})
            self.assertEqual(sink.report()["result"], "unknown")

    def test_late_uncontrolled_and_duplicate_probes(self):
        with receiver([HOOK]) as sink:
            sink.seal(controls(sink))
            post(sink, HOOK)
        self.assertEqual(sink.report()["result"], "unknown")
        with receiver([HOOK]) as sink:
            sink.seal(controls(sink, early=True))
        self.assertEqual(sink.report()["result"], "unknown")
        with receiver([]) as sink:
            controls(sink)
            sink.seal(controls(sink))
        self.assertEqual(sink.report()["result"], "unknown")

    def test_shared_omissions_and_extra_work_survive_other_gaps(self):
        with receiver([HOOK]) as sink:
            sink.seal(controls(sink))
        dropped = sink.report()
        self.assertEqual(dropped["result"], "different")
        self.assertEqual(compare_receipts(dropped, dropped)["result"], "different")
        with receiver([]) as sink:
            controls(sink)
            post(sink, HOOK)
        extra = sink.report()
        self.assertEqual(extra["result"], "different")
        self.assertEqual(compare_receipts(extra, None)["result"], "different")

    def test_no_offline_trust_in_driver_claims(self):
        with receiver([]) as sink:
            sink.seal(controls(sink))
        report = sink.report()
        self.assertEqual(compare_receipts(report, report)["result"], "match")
        for change in (
            {"controls": ["http"]},
            {"completed": False},
            {"received": ["http:bad"]},
            {"expected": validate([MAIL])},
            {"received": validate([HOOK])},
            {"result": "unknown"},
            {"gaps": ["missing"]},
        ):
            forged = {**report, **change}
            self.assertFalse(valid(forged))
            self.assertEqual(compare_receipts(report, forged)["result"], "unknown")

    def test_connection_without_a_request_is_not_confirmed_silence(self):
        with receiver([]) as sink:
            ack = controls(sink)
            addr = urlsplit(sink.env["EQUIV_HTTP_URL"])
            with socket.create_connection(
                (addr.hostname, addr.port), timeout=3
            ) as client:
                client.shutdown(socket.SHUT_WR)
                self.assertEqual(client.recv(1), b"")
            sink.seal(ack)
        self.assertEqual(sink.report()["result"], "unknown")

    def test_truncated_message_and_unsupported_mail_never_mean_absence(self):
        with receiver([]) as sink:
            ack = controls(sink)
            addr = urlsplit(sink.env["EQUIV_HTTP_URL"])
            with socket.create_connection(
                (addr.hostname, addr.port), timeout=3
            ) as client:
                client.sendall(b"POST /notice HTTP/1.0\r\nContent-Length: 4\r\n\r\nA")
                client.shutdown(socket.SHUT_WR)
                self.assertIn(b"400", client.recv(100))
            sink.seal(ack)
        self.assertEqual(sink.report()["result"], "unknown")
        with receiver([]) as sink:
            ack = controls(sink)
            with self.assertRaises(smtplib.SMTPException):
                mail(sink, MAIL, multipart=True)
            sink.seal(ack)
        self.assertEqual(sink.report()["result"], "unknown")

    def test_conflicting_or_invalid_mime_cannot_confirm_a_delivery(self):
        for headers in (
            b"Content-Type: broken",
            b"Content-Type: text/plain\r\nContent-Type: text/html",
            b"Content-Transfer-Encoding: 7bit\r\nContent-Transfer-Encoding: base64",
        ):
            with receiver([]) as sink:
                ack = controls(sink)
                with (
                    smtplib.SMTP(
                        sink.env["EQUIV_SMTP_HOST"],
                        int(sink.env["EQUIV_SMTP_PORT"]),
                        local_hostname="localhost",
                        timeout=3,
                    ) as client,
                    self.assertRaises(smtplib.SMTPException),
                ):
                    client.sendmail(
                        MAIL["from"],
                        MAIL["to"],
                        b"Subject: hi\r\n" + headers + b"\r\n\r\nabc\r\n",
                    )
                sink.seal(ack)
            self.assertEqual(sink.report()["result"], "unknown")

    def test_invalid_spec_does_not_launch_and_failed_drivers_do_not_match(self):
        for bad in (
            [{"channel": "http", "body": "a", "path": "//external"}],
            [{**MAIL, "to": []}],
            [{**HOOK, "body": None}],
            [{**HOOK, "path": "/_equiv/control"}],
            [HOOK] * 257,
            None,
        ):
            with (
                patch("equivalence.delivery.listen") as listen,
                self.assertRaises(Unsupported),
            ):
                run_deliveries({"input": {}, "expected": bad}, "bad", "bad")
            listen.assert_not_called()
        silent = shlex.join([sys.executable, "-c", "pass"])
        self.assertEqual(
            run_deliveries({"input": {}, "expected": []}, silent, silent)["result"],
            "unknown",
        )
