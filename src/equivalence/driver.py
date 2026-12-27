"""Exchange one JSON line per request with a trusted local test process."""

import json
import subprocess
from contextlib import contextmanager
from queue import Empty, Queue
from threading import Thread
from time import monotonic

from .observation_json import read_json


@contextmanager
def driver(command, *, env=None, timeout=90):
    """Run a trusted line-oriented test driver, never via a shell."""
    with subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env
    ) as proc:
        replies = Queue()

        def read():
            try:
                for line in proc.stdout:
                    replies.put(line)
            finally:
                replies.put(None)

        reader = Thread(target=read, daemon=True)
        reader.start()

        def dispatch(request):
            payload = (json.dumps(request, allow_nan=False) + "\n").encode()
            deadline = monotonic() + timeout
            errors = []

            def write():
                try:
                    proc.stdin.write(payload)
                    proc.stdin.flush()
                except OSError as exc:
                    errors.append(exc)

            # A stalled worker can fill the pipe before it reads a large job.
            writer = Thread(target=write, daemon=True)
            writer.start()
            writer.join(timeout)
            if writer.is_alive():
                proc.kill()
                writer.join(timeout=5)
                raise TimeoutError("test driver did not read its input")
            if errors:
                raise errors[0]
            try:
                line = replies.get(timeout=max(0, deadline - monotonic()))
            except Empty:
                raise TimeoutError("test driver did not flush a reply") from None
            if line is None:
                raise ValueError("test driver exited before replying")
            return read_json(line)

        try:
            yield dispatch
            proc.stdin.close()
            code = proc.wait(timeout=15)
            reader.join(timeout=5)
            if code != 0 or reader.is_alive() or replies.get_nowait() is not None:
                raise ValueError("test driver failed or returned extra data")
        finally:
            if proc.poll() is None:
                proc.kill()
            reader.join(timeout=5)
