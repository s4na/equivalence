"""Independent, read-only snapshots of named loopback service fixtures."""

import math
import re
import socket
from decimal import Decimal
from http.client import HTTPConnection, HTTPException

from .model import Unsupported
from .observation_json import read_json
from .services import _LIMIT, _LOCAL, _TIMEOUT, _resp, _value

_DOCUMENT = re.compile(
    r"[a-z0-9][a-z0-9_.-]{0,254}/[A-Za-z0-9_~-][A-Za-z0-9._~-]{0,511}"
)
_READS = {
    b"string": (b"GET",),
    b"hash": (b"HGETALL",),
    b"list": (b"LRANGE", b"0", b"-1"),
    b"set": (b"SMEMBERS",),
    b"zset": (b"ZRANGE", b"0", b"-1", b"WITHSCORES"),
}


def valid_targets(targets):
    if (
        not isinstance(targets, dict)
        or not targets
        or targets.keys() - {"redis", "search"}
    ):
        return False
    for layer, names in targets.items():
        if not isinstance(names, list) or not 1 <= len(names) <= 64:
            return False
        for name in names:
            if not isinstance(name, str):
                return False
            if layer == "search":
                if not _DOCUMENT.fullmatch(name):
                    return False
            elif not name.strip() or not name.isprintable() or len(name.encode()) > 512:
                return False
        if names != sorted(set(names)):
            return False
    return True


def _blob(value):
    if isinstance(value, str):
        return value.encode()
    if (
        isinstance(value, dict)
        and value.keys() == {"hex"}
        and isinstance(value["hex"], str)
    ):
        raw = bytes.fromhex(value["hex"])
        if _value(raw) == value:
            return raw
    raise ValueError("invalid Redis bytes")


def _valid_redis(value):
    if not isinstance(value, dict) or "hex" in value:
        _blob(value)
        return True
    if len(value) != 1:
        return False
    kind, items = next(iter(value.items()))
    if not isinstance(items, list) or not 1 <= len(items) <= 65536:
        return False
    if kind in ("set", "list"):
        members = [_blob(item) for item in items]
        return kind == "list" or members == sorted(set(members))
    if kind not in ("hash", "zset") or not all(
        isinstance(item, list) and len(item) == 2 for item in items
    ):
        return False
    keys = [_blob(k) for k, _ in items]
    if keys != sorted(set(keys)):
        return False
    for _, field in items:
        if kind == "hash":
            _blob(field)
        elif not isinstance(field, str) or not math.isfinite(float(field)):
            return False
    return True


def _json(value):
    if isinstance(value, dict):
        return all(isinstance(k, str) and _json(v) for k, v in value.items())
    if isinstance(value, list):
        return all(_json(v) for v in value)
    if isinstance(value, (float, Decimal)):
        return math.isfinite(value)
    return value is None or isinstance(value, (int, str))


def valid_snapshot(layer, names, values):
    """Every declared target needs a value, including confirmed absence."""
    if (
        not valid_targets({layer: names})
        or not isinstance(values, dict)
        or values.keys() != set(names)
    ):
        return False
    try:
        return all(
            value is None
            or (
                _valid_redis(value)
                if layer == "redis"
                else isinstance(value, dict) and _json(value)
            )
            for value in values.values()
        )
    except (ValueError, OverflowError, RecursionError):
        return False


def _frame(parts):
    return f"*{len(parts)}\r\n".encode() + b"".join(
        f"${len(part)}\r\n".encode() + part + b"\r\n" for part in parts
    )


def _redis(port, names):
    with (
        socket.create_connection((_LOCAL, port), _TIMEOUT) as client,
        client.makefile("rb") as stream,
    ):

        def read(key, command, *args):
            client.sendall(_frame((command, key, *args)))
            raw = bytearray()
            value = _resp(stream, raw)
            if command == b"TYPE" and raw.startswith(b"+"):
                return value
            if command == b"PTTL" and raw.startswith(b":"):
                return value
            if command == b"GET" and raw.startswith(b"$") and isinstance(value, bytes):
                return value
            if (
                command not in (b"TYPE", b"PTTL", b"GET")
                and isinstance(value, list)
                and all(isinstance(x, bytes) for x in value)
                and raw == _frame(value)
            ):
                return value
            raise ValueError("missing or unsupported Redis reply")

        result = {}
        for name in names:
            key = name.encode()
            kind = read(key, b"TYPE")
            ttl = read(key, b"PTTL")
            if kind == b"none" and ttl == -2:
                result[name] = None
                continue
            if ttl != -1 or kind not in _READS:
                raise ValueError("expiring, missing or unsupported Redis key")
            data = read(key, *_READS[kind])
            if kind == b"string":
                result[name] = _value(data)
            else:
                if kind in (b"hash", b"zset"):
                    data = sorted(
                        [k, v] for k, v in zip(data[::2], data[1::2], strict=True)
                    )
                elif kind == b"set":
                    data.sort()
                result[name] = {kind.decode(): _value(data)}
        return result


def _document(port, name):
    index, doc = name.split("/")
    conn = HTTPConnection(_LOCAL, port, timeout=_TIMEOUT)
    try:
        conn.request("GET", f"/{index}/_doc/{doc}?realtime=true")
        response = conn.getresponse()
        data = response.read(_LIMIT + 1)
        if len(data) > _LIMIT or response.length:
            raise ValueError("invalid document response length")
        body = read_json(data)
    except (HTTPException, Unsupported) as exc:
        raise ValueError("incomplete document response") from exc
    finally:
        conn.close()
    if (
        isinstance(body, dict)
        and body.get("_index") == index
        and body.get("_id") == doc
        and "error" not in body
        and "timed_out" not in body
        and "_shards" not in body
    ):
        if (
            response.status == 404
            and body.get("found") is False
            and "_source" not in body
        ):
            return None
        if (
            response.status == 200
            and body.get("found") is True
            and isinstance(body.get("_source"), dict)
        ):
            return body["_source"]
    raise ValueError("missing or inconsistent document evidence")


def snapshot(ports, targets):
    """Read only selected keys and documents while all job drivers are idle."""
    if not (
        valid_targets(targets)
        and isinstance(ports, dict)
        and ports.keys() == targets.keys()
        and all(type(p) is int and 1 <= p <= 65535 for p in ports.values())
        and len(set(ports.values())) == len(ports)
    ):
        raise ValueError("expected distinct local test ports and explicit targets")
    result = {}
    for layer, names in targets.items():
        port = ports[layer]
        values = (
            _redis(port, names)
            if layer == "redis"
            else {n: _document(port, n) for n in names}
        )
        if not valid_snapshot(layer, names, values):
            raise ValueError("incomplete service snapshot")
        result[layer] = values
    return result
