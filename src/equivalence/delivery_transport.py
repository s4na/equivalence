"""Bounded loopback HTTP and SMTP receivers for trusted disposable fixtures.

Neither receiver forwards traffic. Only complete deliveries enter the observation
window. Unsupported framing or content leaves an explicit gap.
"""

import re
from contextlib import ExitStack, contextmanager
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler
from selectors import EVENT_READ, DefaultSelector
from socketserver import StreamRequestHandler, TCPServer
from threading import Thread

_LIMIT = 1_048_576


class _Listener(TCPServer):
    def __init__(self, handler, window):
        self.window = window
        super().__init__(("127.0.0.1", 0), handler)

    def get_request(self):
        connection, peer = super().get_request()
        connection.settimeout(2)
        return connection, peer

    def stop(self):
        self.shutdown()
        # A queued connection may have sent bytes before the final reply.
        # Never mistake an unprocessed request for confirmed absence.
        with DefaultSelector() as selector:
            selector.register(self, EVENT_READ)
            if selector.select(0):
                self.window.gap("pending connection")

    def handle_error(self, request, client_address):
        # Never copy addresses, payloads or diagnostic exceptions into reports.
        self.window.gap("incomplete transport")


class _HTTP(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_error(self, code, message=None, explain=None):
        self.server.window.gap("unsupported HTTP request")
        super().send_error(code)

    def handle(self):
        self.accepted = False
        super().handle()
        if not self.accepted:
            # The HTTP parser silently closes empty or timed-out connections.
            self.server.window.gap("incomplete HTTP transfer")

    def do_POST(self):
        sizes = self.headers.get_all("Content-Length", [])
        if (
            self.request_version not in ("HTTP/1.0", "HTTP/1.1")
            or self.headers.defects
            or "Transfer-Encoding" in self.headers
            or "Content-Encoding" in self.headers
            or len(sizes) != 1
            or not re.fullmatch(r"[0-9]{1,7}", sizes[0])
            or int(sizes[0]) > _LIMIT
            or self.requestline.split()[1] != self.path
        ):
            self.send_error(400)
            return
        body = self.rfile.read(int(sizes[0]))
        if len(body) != int(sizes[0]):
            self.send_error(400)
            return
        self.server.window.accept(
            {"channel": "http", "path": self.path, "body": body.decode()}
        )
        self.accepted = True
        self.send_response(204)
        self.send_header("Connection", "close")
        self.end_headers()


def _message(data):
    message = BytesParser(policy=policy.default.clone(raise_on_defect=True)).parsebytes(
        data
    )
    # The email parser can silently use the first of conflicting headers
    # or default an invalid type to text/plain. Reject ambiguous inputs.
    for name in ("Content-Type", "Content-Transfer-Encoding", "MIME-Version"):
        fields = message.get_all(name, [])
        if len(fields) > 1 or any(header.defects for header in fields):
            raise ValueError("invalid MIME field")
    if (
        message.is_multipart()
        or message.get_content_type() != "text/plain"
        or "Content-Disposition" in message
        or len(message.get_all("Subject", [])) != 1
        or message["Subject"].defects
        or message.get("Content-Transfer-Encoding", "7bit").lower()
        not in {"7bit", "8bit", "quoted-printable", "base64"}
    ):
        raise ValueError("expected one plain text message")
    return str(message["Subject"]), message.get_content(errors="strict")


class _SMTP(StreamRequestHandler):
    """Receive a small SMTP subset without authentication, TLS or relaying."""

    def line(self, limit):
        data = self.rfile.readline(limit + 1)
        if len(data) > limit or not data.endswith(b"\r\n"):
            raise ValueError("incomplete SMTP line")
        return data[:-2]

    def payload(self):
        data = bytearray()
        while True:
            line = self.line(8192)
            if line == b".":
                return _message(bytes(data))
            data.extend(line.removeprefix(b".") + b"\r\n")
            if len(data) > _LIMIT:
                raise ValueError("message limit")

    def handle(self):
        self.wfile.write(b"220 localhost ESMTP\r\n")
        hello = self.line(1024)
        if not hello.upper().startswith((b"EHLO ", b"HELO ")):
            raise ValueError("expected greeting")
        self.wfile.write(b"250 localhost\r\n")
        sender = None
        recipients = []
        for _ in range(2048):
            line = self.line(1024).decode("ascii")
            if line.upper() == "QUIT":
                if sender is not None:
                    self.server.window.gap("unfinished SMTP envelope")
                self.wfile.write(b"221 closing\r\n")
                return
            if match := re.fullmatch(r"MAIL FROM:\s*<([^<>]+)>", line, re.IGNORECASE):
                if sender is not None:
                    raise ValueError("unfinished envelope")
                sender = match[1]
            elif match := re.fullmatch(r"RCPT TO:\s*<([^<>]+)>", line, re.IGNORECASE):
                if not sender or len(recipients) >= 100:
                    raise ValueError("invalid envelope")
                recipients.append(match[1])
            elif line.upper() == "DATA" and sender and recipients:
                self.wfile.write(b"354 End data with a period\r\n")
                subject, body = self.payload()
                self.server.window.accept(
                    {
                        "channel": "smtp",
                        "from": sender,
                        "to": recipients,
                        "subject": subject,
                        "body": body,
                    }
                )
                sender = None
                recipients = []
            elif line.upper() != "NOOP":
                self.server.window.gap("unsupported SMTP command")
                self.wfile.write(b"500 invalid command\r\n")
                return
            self.wfile.write(b"250 OK\r\n")
        raise ValueError("SMTP command limit")


@contextmanager
def listen(window):
    with ExitStack() as stack:
        ports = []
        for handler in (_HTTP, _SMTP):
            server = stack.enter_context(_Listener(handler, window))
            ports.append(server.server_address[1])
            thread = Thread(target=server.serve_forever, args=(0.01,), daemon=True)
            thread.start()
            stack.callback(thread.join)
            stack.callback(server.stop)
        yield {
            "EQUIV_HTTP_URL": f"http://127.0.0.1:{ports[0]}",
            "EQUIV_SMTP_HOST": "127.0.0.1",
            "EQUIV_SMTP_PORT": str(ports[1]),
        }
