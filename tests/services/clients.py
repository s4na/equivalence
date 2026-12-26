"""Minimal service clients shared with the short-lived test drivers."""

import json
from http.client import HTTPConnection

LOCAL = "127.0.0.1"


def mysql(sql_port, key):
    import pymysql

    return pymysql.connect(
        host=LOCAL,
        port=sql_port,
        user="reader",
        password=key,
        database="demo",
        autocommit=True,
        connect_timeout=3,
        read_timeout=5,
    )


class Clients:
    def __init__(self, db, cache, port):
        self.db, self.cache, self.port = db, cache, port

    def http(self, verb, path, body=None):
        conn = HTTPConnection(LOCAL, self.port, timeout=8)
        try:
            conn.request(
                verb,
                path,
                json.dumps(body) if body else None,
                {"Content-Type": "application/json"},
            )
            res = conn.getresponse()
            data = json.loads(res.read())
            if res.status >= 400:
                raise OSError(res.status)
            return data
        finally:
            conn.close()

    def execute(self, kind, args):
        if kind == "application":
            return True
        if kind == "mysql":
            with self.db.cursor() as cursor:
                cursor.execute(args[0], (args[1],))
                row = cursor.fetchone()
                return row[0] if row else None
        if kind == "search":
            data = self.http("POST", "/catalog/_search", args)
            return [int(hit["_id"]) for hit in data["hits"]["hits"]]
        if kind == "cache" and args[0] == "GET":
            value = self.cache.get(args[1])
            return json.loads(value) if value else None
        if kind == "cache" and args[0] == "SETEX":
            return self.cache.setex(args[1], args[2], json.dumps(args[3]))
        raise ValueError(kind)
