"""Kill only a dedicated test driver at a witnessed MySQL transaction boundary."""

import json
import os
import signal
import subprocess
from collections import Counter
from secrets import token_hex
from selectors import EVENT_READ, EVENT_WRITE, DefaultSelector
from time import monotonic

from .observation_json import read_json


def valid_cut(expected, stop_after, reported, pending, visible, survived):
    """Reconcile reported keys with independent reads on both sides of death."""
    return (
        0 < stop_after < len(expected)
        and len(set(expected)) == len(expected)
        and len(reported) == stop_after
        and len(set(reported)) == len(reported)
        and set(reported) <= set(expected)
        and pending in expected
        and pending not in reported
        and Counter(visible) == Counter(reported)
        and Counter(survived) == Counter(reported)
    )


def _exchange(proc, message, timeout):
    """Leave stdin open at the checkpoint. Bound both a stalled read and write."""
    deadline = monotonic() + timeout
    data = memoryview((json.dumps(message, allow_nan=False) + "\n").encode())
    answer = bytearray()
    with DefaultSelector() as selector:
        for stream in (proc.stdin, proc.stdout):
            os.set_blocking(stream.fileno(), False)
        selector.register(proc.stdin, EVENT_WRITE)
        while True:
            remaining = deadline - monotonic()
            if remaining <= 0 or not selector.select(remaining):
                raise ValueError("driver checkpoint timed out")
            if data:
                data = data[os.write(proc.stdin.fileno(), data) :]
                if not data:
                    selector.unregister(proc.stdin)
                    selector.register(proc.stdout, EVENT_READ)
                continue
            chunk = os.read(proc.stdout.fileno(), 65_536)
            if not chunk or len(answer) + len(chunk) > 4 * 1024 * 1024:
                raise ValueError("missing or oversized driver checkpoint")
            answer.extend(chunk)
            if b"\n" in chunk:
                if answer.count(b"\n") != 1 or not answer.endswith(b"\n"):
                    raise ValueError("unexpected driver output")
                return read_json(answer.decode())


def interrupt(command, env, job, stop_after, reader, *, timeout=90):
    """Witness the open write while the driver waits for input, then terminate it."""
    if os.name != "posix":
        raise ValueError("crash verification requires POSIX")
    token = token_hex(16)
    message = {"token": token, "job": job, "crash": True, "stop_after": stop_after}
    with subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0, env=env
    ) as proc:
        try:
            reply = _exchange(proc, message, timeout)
            if (
                not isinstance(reply, dict)
                or reply.keys()
                != {"token", "id", "pid", "checkpoint", "pages", "pending"}
                or reply["token"] != token
                or reply["id"] != job["id"]
                or type(reply["pid"]) is not int
                or reply["pid"] != proc.pid
                or reply["checkpoint"] != "before_commit"
            ):
                raise ValueError("missing or mismatched crash checkpoint")
            visible = reader()
            dirty = reader(read_uncommitted=True)
            if proc.poll() is not None:
                raise ValueError("driver exited before crash")
            # Only the Popen handle is signaled. Never use a driver-supplied PID.
            proc.kill()
            if proc.wait(timeout=10) != -signal.SIGKILL or proc.stdout.read(1) != b"":
                raise ValueError("unverified driver death or extra output")
        finally:
            if proc.poll() is None:
                proc.kill()
    return reply, visible, dirty, reader()
