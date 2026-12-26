"""Compare what independent local receivers accepted in a bounded operation."""

import hashlib
import json
import os
import re
import shlex
import subprocess
from collections import Counter
from contextlib import contextmanager
from secrets import token_hex
from threading import Lock

from .delivery_transport import listen
from .model import Unsupported, require

_CHANNELS = {"http", "smtp"}
_LIMIT = 256
_MAX_BODY = 1_048_576
_PROBE = "probe@example.invalid"


def classify(expected, received, complete):
    """Missing observations need a closed window. Proven excess cannot disappear."""
    want, got = Counter(expected), Counter(received)
    if got - want:
        return "different"
    if not complete:
        return "unknown"
    return "match" if got == want else "different"


def _address(value):
    return (
        isinstance(value, str)
        and re.fullmatch(r"[^<>@\s]+@[^<>@\s]+", value)
        and value.isascii()
    )


def _fingerprint(item):
    require(isinstance(item, dict), "expected a delivery object")
    channel = item.get("channel")
    body = item.get("body")
    require(
        isinstance(body, str) and len(body.encode()) <= _MAX_BODY,
        "expected a UTF-8 body up to one MiB",
    )
    if channel == "http":
        path = item.get("path")
        require(
            item.keys() == {"channel", "path", "body"}
            and isinstance(path, str)
            and re.fullmatch(r"/[!-~]{0,4095}", path)
            and "#" not in path
            and not path.startswith(("//", "/_equiv/")),
            "expected a local HTTP path and body",
        )
    else:
        recipients = item.get("to")
        subject = item.get("subject")
        require(
            channel == "smtp"
            and item.keys() == {"channel", "from", "to", "subject", "body"}
            and _address(item["from"])
            and isinstance(recipients, list)
            and 1 <= len(recipients) <= 100
            and all(_address(address) for address in recipients)
            and isinstance(subject, str)
            and not ({"\r", "\n"} & set(subject))
            and len(subject.encode()) <= 4096,
            "expected SMTP envelope addresses, subject and plain text",
        )
        # A final transport newline is optional. Keep repeated recipients.
        item = {
            **item,
            "to": sorted(recipients),
            "body": body.replace("\r\n", "\n").removesuffix("\n"),
        }
    data = json.dumps(item, sort_keys=True, separators=(",", ":"))
    return channel + ":" + hashlib.sha256(data.encode()).hexdigest()


def validate(expected):
    require(
        isinstance(expected, list) and len(expected) <= _LIMIT,
        "expected a bounded list of deliveries",
    )
    return sorted(_fingerprint(item) for item in expected)


class _Window:
    def __init__(self, expected):
        self.expected = validate(expected)
        self.token = token_hex(16)
        self.env = {"EQUIV_DELIVERY_TOKEN": self.token}
        self._lock = Lock()
        self._sealed = self._closed = self._completed = False
        self._controls = set()
        self._received = []
        self._gaps = set()

    def gap(self, reason):
        with self._lock:
            self._gaps.add(reason)

    def seal(self, acknowledgement):
        with self._lock:
            if self._sealed:
                self._gaps.add("multiple completions")
            self._sealed = True
            self._completed = (
                isinstance(acknowledgement, dict)
                and acknowledgement.keys() == {"token", "completed"}
                and acknowledgement["token"] == self.token
                and acknowledgement["completed"] is True
            )
            if not self._completed:
                self._gaps.add("invalid completion")

    def accept(self, item):
        channel = item["channel"]
        with self._lock:
            if self._sealed:
                self._gaps.add("late delivery")
            control = (
                item["path"] == "/_equiv/" + self.token and not item["body"]
                if channel == "http"
                else item["from"] == _PROBE
                and item["to"] == [_PROBE]
                and item["subject"] == self.token
                and item["body"].replace("\r\n", "\n").removesuffix("\n") == "probe"
            )
            if control:
                if channel in self._controls:
                    self._gaps.add("duplicate control")
                self._controls.add(channel)
                return
            if self._controls != _CHANNELS:
                self._gaps.add("missing initial control")
            # Keep the first excess receipt as a witness even at the bound.
            if len(self._received) > _LIMIT:
                self._gaps.add("receipt limit")
                raise ValueError("receipt limit")
            self._received.append(_fingerprint(item))

    def close(self):
        self._closed = True
        if self._controls != _CHANNELS:
            self._gaps.add("missing control")
        if not self._completed:
            self._gaps.add("missing completion")

    def report(self):
        require(self._closed, "close the receiver before collecting receipts")
        return {
            "expected": self.expected,
            "received": sorted(self._received),
            "controls": sorted(self._controls),
            "completed": self._completed,
            "gaps": sorted(self._gaps),
            "result": classify(self.expected, self._received, not self._gaps),
        }


@contextmanager
def receiver(expected):
    """Use one window per fresh process. Seal before waiting for process exit."""
    window = _Window(expected)
    try:
        with listen(window) as endpoints:
            window.env.update(endpoints)
            yield window
    except BaseException:
        window.gap("driver or receiver failed")
        raise
    finally:
        window.close()


def valid(report):
    if not isinstance(report, dict) or report.keys() != {
        "expected",
        "received",
        "controls",
        "completed",
        "gaps",
        "result",
    }:
        return False
    for key in ("expected", "received"):
        values = report[key]
        if not (
            isinstance(values, list)
            and len(values) <= _LIMIT + int(key == "received")
            and all(
                isinstance(v, str) and re.fullmatch(r"(http|smtp):[0-9a-f]{64}", v)
                for v in values
            )
            and values == sorted(values)
        ):
            return False
    controls = report["controls"]
    gaps = report["gaps"]
    return (
        isinstance(gaps, list)
        and all(isinstance(reason, str) and reason for reason in gaps)
        and type(report["completed"]) is bool
        and controls in ([], ["smtp"], ["http"], ["http", "smtp"])
        and (bool(gaps) or (report["completed"] and set(controls) == _CHANNELS))
        and report["result"]
        == classify(report["expected"], report["received"], not gaps)
    )


def compare_receipts(a, b):
    """Preserve a confirmed contract violation even if the other side failed."""
    paths = []
    reasons = []
    for side, report in (("left", a), ("right", b)):
        if not valid(report):
            reasons.append(f"{side}: missing or invalid receipts")
            continue
        if report["gaps"]:
            reasons.append(f"{side}: incomplete delivery evidence")
        if report["result"] == "different":
            paths.append("/" + side + "/received")
    if valid(a) and valid(b):
        if a["expected"] != b["expected"]:
            reasons.append("different delivery expectations")
        if not a["gaps"] and not b["gaps"] and a["received"] != b["received"]:
            paths.append("/received")
    return {
        "result": "different" if paths else ("unknown" if reasons else "match"),
        "paths": paths,
        **({"reasons": reasons} if reasons else {}),
    }


def _run(command, spec):
    # Use the normal isolated command protocol without accepting driver-reported effects.
    from .recording import driver

    window = None
    try:
        with (
            receiver(spec["expected"]) as window,
            driver(
                command,
                env={**os.environ, **window.env},
                timeout=spec.get("timeout", 30),
            ) as send,
        ):
            reply = send(spec["input"])
            window.seal(reply.get("delivery") if isinstance(reply, dict) else None)
    except (OSError, ValueError, Unsupported, subprocess.SubprocessError):
        if window is None:
            return {"result": "unknown", "gaps": ["receiver unavailable"]}
    return window.report()


def run_deliveries(spec, left, right):
    require(
        isinstance(spec, dict)
        and {"input", "expected"} <= spec.keys() <= {"input", "expected", "timeout"}
        and isinstance(spec["input"], dict)
        and type(spec.get("timeout", 30)) is int
        and 1 <= spec.get("timeout", 30) <= 90,
        "expected input object, expected deliveries and optional timeout in seconds",
    )
    validate(spec["expected"])
    commands = [shlex.split(command) for command in (left, right)]
    require(all(commands), "expected two driver commands")
    a, b = (_run(command, spec) for command in commands)
    return {"left": a, "right": b, **compare_receipts(a, b)}
