"""Run the catalog handlers. Only SQL and HTTP are reported by the driver."""

import json
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

import redis
from clients import Clients, mysql
from test_catalog import app, trace


def main(root, port):
    with (
        mysql(port, os.environ["CATALOG_PASSWORD"]) as db,
        redis.Redis.from_url(
            os.environ["EQUIV_REDIS_URL"], protocol=2, socket_timeout=5
        ) as cache,
        app(root) as proc,
    ):
        clients = Clients(db, cache, urlsplit(os.environ["EQUIV_SEARCH_URL"]).port)
        for line in sys.stdin:
            spec = json.loads(line)
            if spec["method"] != "GET":
                raise ValueError("expected a catalog GET")
            nodes = trace(proc, clients, spec["path"])["nodes"]
            sql = []
            for node in nodes:
                if node["kind"] == "mysql":
                    template, value = node["value"]["operation"]
                    sql.append({"sql": template.replace("%s", "?"), "args": [value]})
            status, body = nodes[-1]["value"]
            print(
                json.dumps({"http": {"status": status, "body": body}, "sql": sql}),
                flush=True,
            )


if __name__ == "__main__":
    main(Path(sys.argv[1]), int(sys.argv[2]))
