"""Disable an inventory item and invalidate the cache for its color."""

import json
import os
import socket
import sys
from urllib.parse import urlsplit

import redis
from test_catalog import Clients, mysql


def marker(index):
    host, port = os.environ["EQUIV_SQL_EVENTS"].split(":")
    with socket.create_connection((host, int(port)), timeout=5) as conn:
        conn.sendall(f"SQL {index}\n".encode("ascii"))
        with conn.makefile("rb") as reply:
            if reply.readline(4) != b"OK\n":
                raise RuntimeError("missing SQL acknowledgement")


def disable(clients, observer, item, early):
    sql = []

    def execute(query, *args):
        with clients.db.cursor() as cursor:
            changed = cursor.execute(query, args)
        marker(len(sql))
        sql.append({"sql": query.replace("%s", "?"), "args": args})
        return changed

    def invalidate(key):
        clients.cache.delete(key)
        # A second connection samples the row at the cache miss. This reader
        # is outside the request and must never contribute its own SQL to it.
        with observer.cursor() as reader:
            reader.execute("SELECT enabled FROM inventory WHERE id=%s", (item,))
            if reader.fetchone() != (int(early),):
                raise AssertionError("unexpected row visible after cache deletion")

    document = clients.http("GET", f"/catalog/_doc/{item}")
    key = "catalog:" + document["_source"]["color"]
    execute("BEGIN")
    updated = execute("UPDATE inventory SET enabled=0 WHERE id=%s", item)
    if early:
        invalidate(key)
    execute("COMMIT")
    if not early:
        invalidate(key)
    return {"http": {"status": 200, "body": {"updated": updated}}, "sql": sql}


if __name__ == "__main__":
    phase, port = sys.argv[1:]
    with (
        mysql(int(port), os.environ["CATALOG_PASSWORD"]) as db,
        mysql(int(port), os.environ["CATALOG_PASSWORD"]) as observer,
        redis.Redis.from_url(os.environ["EQUIV_REDIS_URL"], socket_timeout=5) as cache,
    ):
        clients = Clients(db, cache, urlsplit(os.environ["EQUIV_SEARCH_URL"]).port)
        for line in sys.stdin:
            item = int(json.loads(line)["path"].removeprefix("/inventory/"))
            print(
                json.dumps(disable(clients, observer, item, phase == "early")),
                flush=True,
            )
