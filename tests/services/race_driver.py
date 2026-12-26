"""Overlap counter updates through the configured service relays."""

import json
import os
import socket
import sys
from contextlib import ExitStack
from urllib.parse import urlsplit

from clients import LOCAL, Clients, mysql


def conditional_increment(clients, document):
    version = (
        f"if_seq_no={document['_seq_no']}&if_primary_term={document['_primary_term']}"
    )
    clients.http(
        "PUT",
        f"/totals/_doc/1?{version}",
        {"total": document["_source"]["total"] + 1},
    )


def increment(clients, modes):
    start = json.loads(input())
    job = start["job"]
    if job["kind"] != "increment":
        raise ValueError("unexpected job")

    # Both jobs must finish every read before either can write.
    sql = []
    if clients.db is not None:
        query = "SELECT enabled FROM inventory WHERE id = 1"
        with clients.db.cursor() as cursor:
            cursor.execute(query)
            if cursor.fetchone() != (1,):
                raise ValueError("counter disabled")
        sql.append({"sql": query, "args": []})
    if clients.cache is not None:
        cached = int(clients.cache.get("tally"))
    if clients.port is not None:
        indexed = clients.http("GET", "/totals/_doc/1")
    stop = {"token": start["token"], "id": job["id"], "checkpoint": "read"}
    print(json.dumps(stop), flush=True)
    resume = json.loads(input())
    if (
        resume["id"] != job["id"]
        or resume["resume"] != "read"
        or resume["token"] == start["token"]
    ):
        raise ValueError("invalid checkpoint release")

    if clients.cache is not None:
        if "redis" in modes:
            clients.cache.set("tally", cached + 1)
        else:
            clients.cache.execute_command("INCR", "tally")
    attempts = 1
    if clients.port is not None:
        if "search" in modes:
            clients.http(
                "PUT", "/totals/_doc/1", {"total": indexed["_source"]["total"] + 1}
            )
        elif "retry" in modes:
            try:
                conditional_increment(clients, indexed)
            except OSError as exc:
                if exc.args != (409,):
                    raise
                attempts += 1
                conditional_increment(clients, clients.http("GET", "/totals/_doc/1"))
        else:
            clients.http(
                "POST",
                "/totals/_update/1?retry_on_conflict=5",
                {
                    "script": {
                        "source": "ctx._source.total += params.step",
                        "params": {"step": 1},
                    }
                },
            )

    # The same acknowledgement can hide a lost update in either service.
    reply = {
        "token": resume["token"],
        "id": job["id"],
        "status": "completed",
        "attempts": attempts,
        "result": {"accepted": True},
        "jobs": [],
        "sql": sql,
    }
    print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    if sys.argv[1] == "reset":
        if sys.argv[2] != "-":
            # Resets are separate processes, outside the recorded jobs. Send
            # this one fixed command without importing the full Redis client.
            with (
                socket.create_connection((LOCAL, int(sys.argv[2])), timeout=5) as cache,
                cache.makefile("rb") as reply,
            ):
                cache.sendall(b"SET tally 0\r\n")
                if reply.readline(6) != b"+OK\r\n":
                    raise ValueError("Redis did not reset the tally")
        if sys.argv[3] != "-":
            Clients(None, None, int(sys.argv[3])).http(
                "PUT", "/totals/_doc/1", {"total": 0}
            )
    else:
        with ExitStack() as stack:
            db = cache = port = None
            if sys.argv[2] != "-":
                db = stack.enter_context(
                    mysql(int(sys.argv[2]), os.environ["CATALOG_PASSWORD"])
                )
            if url := os.environ.get("EQUIV_REDIS_URL"):
                import redis

                cache = stack.enter_context(
                    redis.Redis.from_url(url, protocol=2, socket_timeout=5)
                )
            if url := os.environ.get("EQUIV_SEARCH_URL"):
                port = urlsplit(url).port
            increment(Clients(db, cache, port), sys.argv[3:])
