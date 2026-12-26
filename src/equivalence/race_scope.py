"""Restrict each race relay to the keys and documents in the fixture."""

from urllib.parse import parse_qsl, urlencode, urlsplit

# Single-key commands take the key first. Negative arities are minimums.
_SINGLE = {
    "GET": 1,
    "SET": -2,
    "GETSET": 2,
    "GETDEL": 1,
    "INCR": 1,
    "INCRBY": 2,
    "DECR": 1,
    "DECRBY": 2,
    "HSET": -3,
    "HGET": 2,
    "HGETALL": 1,
    "HMGET": -2,
    "HDEL": -2,
    "HEXISTS": 2,
    "HINCRBY": 3,
    "LPUSH": -2,
    "RPUSH": -2,
    "LPOP": -1,
    "RPOP": -1,
    "LLEN": 1,
    "LRANGE": 3,
    "SADD": -2,
    "SREM": -2,
    "SISMEMBER": 2,
    "SCARD": 1,
    "ZADD": -3,
    "ZREM": -2,
    "ZRANGE": -3,
    "ZSCORE": 2,
}
_ZADD_FLAGS = {"NX", "XX", "GT", "LT", "CH", "INCR"}
_READ_ONLY = {
    "GET",
    "MGET",
    "EXISTS",
    "HGET",
    "HGETALL",
    "HMGET",
    "HEXISTS",
    "LLEN",
    "LRANGE",
    "SISMEMBER",
    "SCARD",
    "ZRANGE",
    "ZSCORE",
}


def _string(value):
    return isinstance(value, str) or (
        isinstance(value, dict)
        and value.keys() == {"hex"}
        and isinstance(value["hex"], str)
        and bytes.fromhex(value["hex"]).hex() == value["hex"]
    )


def redis_keys(db, command, args, targets):
    if type(db) is not int or db != 0 or not isinstance(args, list) or not args:
        raise ValueError("expected Redis DB 0 and explicit keys")
    if not all(_string(arg) for arg in args):
        raise ValueError("invalid Redis argument")
    if command == "SET":
        options = {opt.upper() for opt in args[2:] if isinstance(opt, str)}
        if (
            len(options) != len(args) - 2
            or options - {"NX", "XX", "GET"}
            or {"NX", "XX"} <= options
        ):
            raise ValueError("unsupported Redis write options")
    if command in _SINGLE:
        arity = _SINGLE[command]
        if (
            (len(args) != arity if arity > 0 else len(args) < -arity)
            or command == "HSET"
            and len(args) % 2 == 0
            or command in ("LPOP", "RPOP")
            and len(args) > 2
        ):
            raise ValueError("invalid Redis command arity")
        keys = args[:1]
    elif command in ("MGET", "DEL", "UNLINK", "EXISTS"):
        keys = args
    elif command == "MSET" and len(args) % 2 == 0:
        keys = args[::2]
    else:
        raise ValueError("unsupported concurrent Redis operation")
    if not all(key in targets for key in keys):
        raise ValueError("unobserved Redis key")
    return keys


def _redis_write(command, args, result):
    """Count acknowledged changes, including replacements whose added count is zero."""
    if command in _READ_ONLY:
        return False
    if command in ("SET", "MSET"):
        opts = {arg.upper() for arg in args[2:]} if command == "SET" else set()
        if "GET" in opts:
            if result is not None and not _string(result):
                raise ValueError("invalid previous Redis value")
            # SET GET returns the previous value even for a rejected condition.
            return ("NX" not in opts or result is None) and (
                "XX" not in opts or result is not None
            )
        if result is None and opts & {"NX", "XX"}:
            return False
        if result != "OK":
            raise ValueError("missing Redis write acknowledgement")
        return True
    if command in ("GETDEL", "GETSET"):
        if result is not None and not _string(result):
            raise ValueError("invalid previous Redis value")
        return command == "GETSET" or result is not None
    if command in ("LPOP", "RPOP"):
        if result is None:
            return False
        if len(args) == 1 and _string(result):
            return True
        if len(args) == 2 and isinstance(result, list) and all(map(_string, result)):
            return bool(result)
        raise ValueError("invalid Redis pop response")
    if command == "ZADD":
        # Stop at the first score. A member can itself be named NX or CH.
        flags = []
        for arg in args[1:]:
            if not isinstance(arg, str) or arg.upper() not in _ZADD_FLAGS:
                break
            flags.append(arg.upper())
        pairs = len(args) - 1 - len(flags)
        if pairs < 2 or pairs % 2 or "INCR" in flags and pairs != 2:
            raise ValueError("missing Redis score or member")
        if "INCR" in flags:
            return result is not None
        if ("NX" in flags or "CH" in flags) and type(result) is int:
            return result > 0
    if type(result) is not int:
        raise ValueError("missing Redis integer response")
    if command in ("DEL", "UNLINK", "HDEL", "SADD", "SREM", "ZREM", "LPUSH", "RPUSH"):
        return result > 0
    return True


def document(method, path, targets):
    url = urlsplit(path)
    parts = url.path.split("/")
    if (
        len(parts) != 4
        or parts[0]
        or url.scheme
        or url.netloc
        or url.fragment
        or f"{parts[1]}/{parts[3]}" not in targets
        or not (
            parts[2] == "_doc"
            and method in ("GET", "PUT", "POST", "DELETE")
            or parts[2] == "_update"
            and method == "POST"
        )
    ):
        raise ValueError("unobserved document")
    params = parse_qsl(url.query, keep_blank_values=True, strict_parsing=True)
    if len(dict(params)) != len(params) or any(
        k
        not in {
            "retry_on_conflict",
            "refresh",
            "if_seq_no",
            "if_primary_term",
            "realtime",
        }
        for k, _ in params
    ):
        raise ValueError("unsupported document options")
    return parts[1], parts[3]


def _versioned_path(method, path, key, versions):
    url = urlsplit(path)
    params = dict(parse_qsl(url.query, keep_blank_values=True))
    if {"if_seq_no", "if_primary_term"} & params.keys():
        pair = params.get("if_seq_no"), params.get("if_primary_term")
        if method == "GET" or key not in versions or pair != versions[key]:
            raise ValueError("unobserved document version")
        for name in ("if_seq_no", "if_primary_term"):
            params[name] = "observed"
        path = url._replace(query=urlencode(sorted(params.items()))).geturl()
    return path


def search_call(method, path, body, status, reply, targets, versions):
    """Keep document contents and acknowledgements, not server-assigned counters."""
    index, doc = document(method, path, targets)
    if (
        not isinstance(reply, dict)
        or reply.get("timed_out")
        or not isinstance(reply.get("_shards", {}), dict)
        or reply.get("_shards", {}).get("failed")
    ):
        raise ValueError("incomplete document response")
    key = (index, doc)
    path = _versioned_path(method, path, key, versions)

    if (
        status == 409
        and method != "GET"
        and isinstance(reply.get("error"), dict)
        and reply["error"].get("type") == "version_conflict_engine_exception"
    ):
        result = {"error": "version_conflict_engine_exception"}
    elif reply.get("_index") != index or reply.get("_id") != doc or "error" in reply:
        raise ValueError("unexpected document identity")
    elif method == "GET":
        versions.pop(key, None)
        if status == 404 and reply.get("found") is False and "_source" not in reply:
            result = {"found": False}
        elif (
            status == 200
            and reply.get("found") is True
            and isinstance(reply.get("_source"), dict)
        ):
            result = {"found": True, "_source": reply["_source"]}
            if all(type(reply.get(k)) is int for k in ("_seq_no", "_primary_term")):
                versions[key] = str(reply["_seq_no"]), str(reply["_primary_term"])
        else:
            raise ValueError("missing document body")
    else:
        result = {"result": reply.get("result")}
    return {
        "method": method,
        "path": path,
        "body": body,
        "status": status,
        "result": result,
    }


def _search_target(call, targets, versions):
    if call.keys() != {"method", "path", "body", "status", "result"} or not isinstance(
        call["path"], str
    ):
        raise ValueError("incomplete document call")
    method, status, result = call["method"], call["status"], call["result"]
    index, doc = document(method, call["path"], targets)
    if not isinstance(result, dict) or type(status) is not int:
        raise ValueError("incomplete document result")
    if method == "GET":
        valid = (
            status == 404
            and result == {"found": False}
            and result.get("found") is False
            or status == 200
            and result.keys() == {"found", "_source"}
            and result["found"] is True
            and isinstance(result["_source"], dict)
        )
    elif status == 409:
        valid = result == {"error": "version_conflict_engine_exception"}
    elif method == "DELETE":
        valid = (
            status == 200
            and result == {"result": "deleted"}
            or status == 404
            and result == {"result": "not_found"}
        )
    else:
        valid = isinstance(call["body"], dict) and (
            status == 201
            and result == {"result": "created"}
            or status == 200
            and result.get("result") in ("updated", "noop", "deleted")
        )
    if not valid:
        raise ValueError("inconsistent document acknowledgement")
    key = (index, doc)
    _versioned_path(method, call["path"], key, versions)
    if method == "GET":
        versions.pop(key, None)
        if status == 200:
            versions[key] = ("observed", "observed")
    return f"{index}/{doc}"


def observed(layer, calls, targets):
    """Validate the same target scope on replay and for saved observations."""
    if not isinstance(calls, list) or not all(isinstance(c, dict) for c in calls):
        raise ValueError("missing or invalid service calls")
    seen, writes = set(), set()
    versions = {}
    for call in calls:
        if layer == "redis":
            if call.keys() != {"command", "args", "db", "result"} or not isinstance(
                call["command"], str
            ):
                raise ValueError("incomplete Redis call")
            command = call["command"]
            keys = redis_keys(call["db"], command, call["args"], targets)
            if _redis_write(command, call["args"], call["result"]):
                writes.update(keys)
        else:
            keys = [_search_target(call, targets, versions)]
            if call["method"] != "GET" and call["result"].get("result") in (
                "created",
                "updated",
                "deleted",
            ):
                writes.update(keys)
        seen.update(keys)
    return seen, writes
