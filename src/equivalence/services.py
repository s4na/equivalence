"""Observe calls to isolated Redis and OpenSearch ports on a per-driver relay."""

import math
import re
import socket
import threading
from contextlib import ExitStack, contextmanager, suppress
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler
from socketserver import StreamRequestHandler, ThreadingTCPServer
from urllib.parse import parse_qsl, urlencode, urlsplit

from . import race_scope
from .model import Unsupported
from .observation_json import read_json

_LOCAL = "127.0.0.1"
_TIMEOUT = 10
_LIMIT = 4 * 1024 * 1024


class _Capture:
    def __init__(self, timeline, targets=None):
        self.targets = targets
        self.versions = {}
        self.timeline = timeline
        self.env = {}
        self.layers = []
        self.lock = threading.Lock()
        self.active = None
        self.pending = set()
        self.gaps = {}

    def begin(self):
        with self.lock:
            if self.active is not None:
                raise ValueError("already capturing a request")
            self.active = {name: {"calls": []} for name in self.layers}
            self.active["issues"], self.gaps = self.gaps, {}
            if self.timeline:
                self.active["timeline"] = {"events": []}
                self.next_sql = 0

    def end(self, *, allow_idle=False):
        """Optional segments may be idle. Failure and pending calls remain issues."""
        with self.lock:
            if self.active is None:
                raise ValueError("no request in progress")
            trace, self.active = self.active, None
            for name in self.layers:
                if name in self.pending or (
                    not allow_idle and not trace[name]["calls"]
                ):
                    trace["issues"].setdefault(
                        name, "missing or unfinished service call"
                    )
            if self.timeline and (self.pending or trace["issues"]):
                trace["issues"].setdefault("timeline", "incomplete service order")
            return trace

    def fail(self, name):
        with self.lock:
            issues = self.active["issues"] if self.active is not None else self.gaps
            issues[name] = "failed or unsupported service call"

    @contextmanager
    def observe(self, name):
        # Finish the observation before releasing the reply to the client.
        # A late reply must never be attributed to the following request.
        with self.lock:
            trace = self.active
            if name in self.pending or trace is None:
                raise ValueError("concurrent or unscoped service call")
            if self.timeline and self.pending:
                trace["issues"]["timeline"] = "overlapping service calls"
            self.pending.add(name)
        call = {}
        try:
            yield call
        finally:
            with self.lock:
                self.pending.remove(name)
                self._finish(trace, name, call)

    def _finish(self, trace, name, call):
        if self.active is not trace:
            # Reject a late SQL acknowledgement across request boundaries.
            call.clear()
            return
        if not call:
            layer = "timeline" if name == "mysql" else name
            trace["issues"][layer] = "incomplete service call"
            return
        if name == "mysql":
            self.next_sql += 1
        else:
            trace[name]["calls"].append(call)
        if self.timeline:
            trace["timeline"]["events"].append(name)


class _Relay(ThreadingTCPServer):
    daemon_threads = True

    def __init__(self, handler, capture, layer, port):
        self.capture, self.layer, self.port = capture, layer, port
        self.clients = set()
        super().__init__((_LOCAL, 0), handler)

    def get_request(self):
        client, address = super().get_request()
        with self.capture.lock:
            self.clients.add(client)
        return client, address

    def close_request(self, request):
        with self.capture.lock:
            self.clients.discard(request)
        super().close_request(request)

    def server_close(self):
        with self.capture.lock:
            for client in self.clients:
                with suppress(OSError):
                    client.shutdown(socket.SHUT_RDWR)
        super().server_close()

    def handle_error(self, request, client_address):
        # Tracebacks can contain request or connection data.
        self.capture.fail(self.layer)


class _SQLMarker(StreamRequestHandler):
    """Acknowledge each finished SQL call before its driver can continue."""

    timeout = _TIMEOUT

    def handle(self):
        capture = self.server.capture
        with capture.observe("mysql") as marker:
            expected = f"SQL {capture.next_sql}\n".encode()
            with suppress(OSError):
                if self.rfile.readline(32) == expected:
                    marker["valid"] = True
        if marker:
            self.wfile.write(b"OK\n")


@contextmanager
def service_capture(redis_port=None, search_port=None, *, timeline=False, targets=None):
    """Route trusted drivers via ephemeral loopback listeners, one per target."""
    capture = _Capture(timeline, targets)
    with ExitStack() as stack:

        def listen(handler, layer, port):
            server = stack.enter_context(_Relay(handler, capture, layer, port))
            thread = threading.Thread(
                target=server.serve_forever, args=(0.05,), daemon=True
            )
            thread.start()
            stack.callback(thread.join, 1)
            stack.callback(server.shutdown)
            return f"{_LOCAL}:{server.server_address[1]}"

        for layer, port, scheme, handler in (
            ("redis", redis_port, "redis", _Redis),
            ("search", search_port, "http", _Search),
        ):
            if port is None:
                continue
            if type(port) is not int or not 1 <= port <= 65535:
                raise ValueError("expected a local service port")
            capture.layers.append(layer)
            address = listen(handler, layer, port)
            capture.env[f"EQUIV_{layer.upper()}_URL"] = f"{scheme}://{address}"
        if timeline:
            capture.env["EQUIV_SQL_EVENTS"] = listen(_SQLMarker, "timeline", None)
        yield capture


def _bytes(stream, raw, length):
    if length < 0 or length + len(raw) > _LIMIT:
        raise ValueError("invalid Redis length")
    data = stream.read(length)
    if len(data) != length:
        raise ValueError("truncated Redis frame")
    raw.extend(data)
    return data


def _resp(stream, raw, depth=0):
    """Read exactly one framed message and preserve its bytes for forwarding."""
    line = stream.readline(min(65536, _LIMIT - len(raw)))
    if depth > 20 or not line.endswith(b"\r\n"):
        raise ValueError("invalid Redis frame")
    raw.extend(line)
    kind, data = line[:1], line[1:-2]
    if kind in (b"+", b"-"):
        return data
    if kind == b":":
        return int(data)
    if kind == b",":
        return _score(data)
    if line in (b"$-1\r\n", b"*-1\r\n", b"_\r\n"):
        return None
    if kind == b"$":
        value = _bytes(stream, raw, int(data))
        if _bytes(stream, raw, 2) != b"\r\n":
            raise ValueError("invalid Redis string")
        return value
    if kind in (b"*", b"%"):
        # Redis 3 protocol HELLO returns a map. Keep the order on the wire.
        count = int(data) * (2 if kind == b"%" else 1)
        if 0 <= count <= 65536:
            return [_resp(stream, raw, depth + 1) for _ in range(count)]
    raise ValueError("unsupported Redis frame")


def _value(value):
    if isinstance(value, list):
        return [_value(item) for item in value]
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except UnicodeDecodeError:
            return {"hex": value.hex()}
    return value


# Restrict the test endpoint to ordinary single-request data commands.
# fmt: off
_COMMANDS = {
    "GET", "MGET", "SET", "SETEX", "PSETEX", "MSET", "GETSET", "GETDEL", "GETEX",
    "DEL", "UNLINK", "EXISTS", "INCR", "INCRBY", "DECR", "DECRBY",
    "EXPIRE", "PEXPIRE", "TTL", "PTTL", "PERSIST",
    "HSET", "HGET", "HGETALL", "HMGET", "HDEL", "HEXISTS", "HINCRBY",
    "LPUSH", "RPUSH", "LPOP", "RPOP", "LLEN", "LRANGE",
    "SADD", "SREM", "SISMEMBER", "SCARD", "ZADD", "ZREM", "ZRANGE", "ZSCORE",
}
# fmt: on


def _score(data):
    # Redis scores are doubles, sent as bulk strings in RESP2 and doubles in RESP3.
    if not isinstance(data, (bytes, float)) or not math.isfinite(float(data)):
        raise ValueError("unsupported Redis score")
    return float(data)


def _pairs(result):
    if not isinstance(result, list):
        raise TypeError("expected Redis pairs")
    if result and isinstance(result[0], list):
        if any(not isinstance(pair, list) or len(pair) != 2 for pair in result):
            raise ValueError("invalid Redis pairs")
    else:
        result = list(zip(result[::2], result[1::2], strict=True))
    if any(not isinstance(key, bytes) for key, _ in result):
        raise ValueError("invalid Redis member")
    return result


def _redis_call(db, command, args, result):
    if command == "HGETALL":
        # Hash iteration order has no meaning. Preserve binary fields and values.
        pairs = _pairs(result)
        if not all(isinstance(value, bytes) for _, value in pairs):
            raise ValueError("invalid Redis hash")
        result = [list(pair) for pair in sorted(pairs)]
    elif command == "ZRANGE" and b"WITHSCORES" in (a.upper() for a in args[3:]):
        result = [[member, _score(score)] for member, score in _pairs(result)]
    elif result is not None and (
        command == "ZSCORE" or command == "ZADD" and not isinstance(result, int)
    ):
        result = _score(result)
    event = {
        "db": db,
        "command": command,
        "args": _value(args),
        "result": _value(result),
    }
    if command in ("SETEX", "PSETEX"):
        args = [args[0], args[2], b"EX" if command == "SETEX" else b"PX", args[1]]
        event["command"] = "SET"
    if event["command"] == "SET":
        options = [opt.upper() for opt in args[2:]]
        for unit, scale in ((b"EX", 1000), (b"PX", 1)):
            if unit in options:
                idx = options.index(unit)
                event["ttl_ms"] = int(options[idx + 1]) * scale
                del options[idx : idx + 2]
        event["args"] = _value(args[:2] + options)
    return event


class _Redis(StreamRequestHandler):
    timeout = _TIMEOUT

    def handle(self):
        self.db = 0
        try:
            with (
                socket.create_connection(
                    (_LOCAL, self.server.port), _TIMEOUT
                ) as upstream,
                upstream.makefile("rb") as replies,
            ):
                while True:
                    # Pooled connections may be idle between captures.
                    self.connection.settimeout(None)
                    if not self.rfile.peek(1):
                        break
                    self.connection.settimeout(_TIMEOUT)
                    raw = bytearray()
                    parts = _resp(self.rfile, raw)
                    if (
                        not raw.startswith(b"*")
                        or not isinstance(parts, list)
                        or not parts
                        or not all(isinstance(x, bytes) for x in parts)
                    ):
                        raise ValueError("expected Redis command")
                    command, args = parts[0].decode("ascii").upper(), parts[1:]
                    reply = bytearray()
                    if command in _COMMANDS:
                        targets = self.server.capture.targets
                        if targets is not None:
                            race_scope.redis_keys(
                                self.db, command, _value(args), targets["redis"]
                            )
                        with self.server.capture.observe("redis") as call:
                            upstream.sendall(raw)
                            result = _resp(replies, reply)
                            if not reply.startswith(b"-"):
                                call.update(_redis_call(self.db, command, args, result))
                    elif (
                        command in ("PING", "SELECT")
                        or (command == "HELLO" and args in ([], [b"2"], [b"3"]))
                        or (
                            command == "CLIENT"
                            and args
                            and args[0].upper()
                            in (b"SETINFO", b"SETNAME", b"MAINT_NOTIFICATIONS")
                        )
                    ):
                        if (
                            self.server.capture.targets is not None
                            and command == "SELECT"
                            and args != [b"0"]
                        ):
                            raise ValueError(
                                "concurrent Redis trials require database zero"
                            )
                        upstream.sendall(raw)
                        _resp(replies, reply)
                        if command == "SELECT" and reply.startswith(b"+OK"):
                            self.db = int(args[0])
                        if command != "CLIENT" and reply.startswith(b"-"):
                            self.server.capture.fail("redis")
                    else:
                        raise ValueError("unsupported Redis command")
                    self.wfile.write(reply)
        except (OSError, TypeError, ValueError):
            self.server.capture.fail("redis")


class _Search(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = _TIMEOUT

    def log_message(self, *args):
        pass

    def send_error(self, code, message=None, explain=None):
        self.server.capture.fail("search")
        self.close_connection = True
        self.send_response_only(code)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _request(self):
        # Restrict forwarding to JSON endpoints on this single loopback node.
        url = urlsplit(self.path)
        path = url.path.split("/")
        params = parse_qsl(url.query, keep_blank_values=True, errors="strict")
        types = self.headers.get_all("Content-Type", ["application/json"])
        if (
            url.scheme
            or url.netloc
            or url.fragment
            or not url.path.startswith("/")
            or any(part in ("", ".", "..") for part in path[1:])
            or not (
                path[-1] in ("_search", "_count", "_refresh")
                or len(path) == 4
                and path[2] == "_doc"
                or self.server.capture.targets is not None
                and len(path) == 4
                and path[2] == "_update"
            )
            or len(types) != 1
            or not re.fullmatch(
                r'application/json(?:[ \t]*;[ \t]*charset=(?:utf-8|"utf-8"))?',
                types[0].strip(),
                re.IGNORECASE,
            )
            or "Transfer-Encoding" in self.headers
            or "Content-Encoding" in self.headers
            or "Authorization" in self.headers
            or "Proxy-Authorization" in self.headers
            or any(
                key.lower() in ("password", "api_key", "token", "access_token")
                for key, _ in params
            )
        ):
            raise ValueError("unsupported search request")
        lengths = self.headers.get_all("Content-Length", ["0"])
        size = int(lengths[0])
        if len(lengths) != 1 or not 0 <= size <= _LIMIT:
            raise ValueError("invalid search request size")
        data = self.rfile.read(size)
        if len(data) != size:
            raise ValueError("incomplete search request")
        # Canonicalize the observation only. Repeated values keep their order.
        query = urlencode(sorted(params, key=lambda item: item[0]))
        if self.server.capture.targets is not None:
            race_scope.document(
                self.command, self.path, self.server.capture.targets["search"]
            )
        return data, types[0], url._replace(query=query).geturl()

    def _forward(self):
        server = self.server
        conn = HTTPConnection(_LOCAL, server.port, timeout=_TIMEOUT)
        try:
            with server.capture.observe("search") as call:
                payload, content_type, path = self._request()
                body = read_json(payload) if payload else None
                conn.request(
                    self.command,
                    self.path,
                    payload,
                    {"Content-Type": content_type},
                )
                response = conn.getresponse()
                data = response.read(_LIMIT + 1)
                if len(data) > _LIMIT or response.length:
                    raise ValueError("unsupported search response size")
                if server.capture.targets is not None:
                    call.update(
                        race_scope.search_call(
                            self.command,
                            path,
                            body,
                            response.status,
                            read_json(data),
                            server.capture.targets["search"],
                            server.capture.versions,
                        )
                    )
                elif 200 <= response.status < 300:
                    result = read_json(data)
                    if (
                        not isinstance(result, dict)
                        or result.get("timed_out")
                        or result.get("_shards", {}).get("failed")
                    ):
                        server.capture.fail("search")
                    else:
                        result.pop("took", None)
                        call.update(
                            method=self.command,
                            path=path,
                            body=body,
                            status=response.status,
                            result=result,
                        )
            self.send_response_only(response.status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except (HTTPException, OSError, Unsupported, ValueError):
            self.send_error(502)
        finally:
            conn.close()

    do_GET = do_POST = do_PUT = _forward

    def do_DELETE(self):
        if self.server.capture.targets is None:
            self.send_error(501)
        else:
            self._forward()
