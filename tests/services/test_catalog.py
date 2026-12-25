"""Run isolated, synthetic requests against disposable loopback services."""

import json
import os
import secrets
import select
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from collections import Counter, defaultdict
from contextlib import contextmanager
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

import pymysql
import redis

from equivalence.flows import compare_case
from equivalence.graphs import SERVICES, Capture, graphs
from equivalence.recording import record_cases

APPS = Path(__file__).resolve().parents[1] / "apps"
LOCAL = "127.0.0.1"
CASES = {
    "cold": "/catalog/red",
    "warm": "/catalog/red",
    "empty": "/catalog/green",
    "invalid": "/catalog/7",
}


def start(cls, image, port, *args, env=None):
    cid = subprocess.check_output(
        ["docker", "run", "--rm", "-d", "-p", f"{LOCAL}::{port}", *args, image],
        text=True,
        env=env,
    ).strip()
    cls.addClassCleanup(
        subprocess.run, ["docker", "stop", cid], stdout=subprocess.DEVNULL, timeout=40
    )
    addr = subprocess.check_output(["docker", "port", cid, str(port)], text=True)
    return cid, int(addr.strip().split(":")[-1])


def mysql(sql_port, key):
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


class Services(Clients):
    def __init__(self, cls):
        self.key = secrets.token_hex(18)
        self.mysql_id, self.mysql_port = start(
            cls,
            "mysql:8.0.42",
            3306,
            "-e",
            "MYSQL_DATABASE=demo",
            "-e",
            "MYSQL_RANDOM_ROOT_PASSWORD=yes",
            "-e",
            "MYSQL_USER=reader",
            "-e",
            "MYSQL_PASSWORD",
            env={**os.environ, "MYSQL_PASSWORD": self.key},
        )
        _, self.redis_port = start(cls, "redis:7.0-alpine", 6379)
        self.cache = redis.Redis(host=LOCAL, port=self.redis_port, socket_timeout=5)
        _, self.port = start(
            cls,
            "opensearchproject/opensearch:3.10.1",
            9200,
            "-e",
            "discovery.type=single-node",
            "-e",
            "DISABLE_INSTALL_DEMO_CONFIG=true",
            "-e",
            "DISABLE_SECURITY_PLUGIN=true",
            "-e",
            "OPENSEARCH_JAVA_OPTS=-Xms512m -Xmx512m",
        )
        for _ in range(100):
            try:
                self.cache.ping()
                self.http("GET", "/")
                self.db = mysql(self.mysql_port, self.key)
                break
            except (OSError, pymysql.MySQLError, redis.RedisError):
                time.sleep(1)
        else:
            raise RuntimeError("temporary services did not start")
        cls.addClassCleanup(self.db.close)
        cls.addClassCleanup(self.cache.close)
        self.http(
            "PUT",
            "/catalog",
            {
                "settings": {"number_of_replicas": 0},
                "mappings": {
                    "properties": {
                        "color": {"type": "keyword"},
                        "rank": {"type": "integer"},
                    }
                },
            },
        )
        with self.db.cursor() as cur:
            cur.execute(
                "CREATE TABLE inventory (id INT PRIMARY KEY, title VARCHAR(32), enabled INT)"
            )
            for i, (name, color, rank, enabled) in enumerate(
                [
                    ("kite", "red", 3, 1),
                    ("ball", "red", 1, 1),
                    ("pen", "blue", 2, 1),
                    ("box", "red", 4, 0),
                ],
                1,
            ):
                cur.execute(
                    "INSERT INTO inventory VALUES (%s,%s,%s)", (i, name, enabled)
                )
                self.http("PUT", f"/catalog/_doc/{i}", {"color": color, "rank": rank})
        self.http("POST", "/catalog/_refresh")


def trace(proc, services, path):
    capture = Capture({"method": "GET", "path": path})
    producers = defaultdict(list, request=[0])
    counts = Counter(dict.fromkeys(SERVICES, 0))
    message = path
    for _ in range(32):
        proc.stdin.write(json.dumps(message) + "\n")
        proc.stdin.flush()
        if not select.select([proc.stdout], [], [], 90)[0]:
            raise TimeoutError("unresponsive fixture")
        kind, args, *extra = json.loads(proc.stdout.readline())
        if kind == "response":
            return capture.finish(
                args, *producers["application"][-1:], coverage=dict(counts)
            )
        parents = [i for group in extra[0] for i in producers[group]]
        message = services.execute(kind, args)
        if kind in SERVICES:
            counts[kind] += 1
        token = capture.record(kind, {"operation": args, "result": message}, *parents)
        producers[kind].append(token)
    raise RuntimeError("too many interactions")


@contextmanager
def app(root):
    command = (
        ["ruby", "catalog_probe.rb"]
        if root.name == "rails"
        else ["go", "run", "./cmd/catalog"]
    )
    with subprocess.Popen(
        command,
        cwd=root,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env={**os.environ, "GOWORK": "off"},
    ) as proc:
        try:
            yield proc
        finally:
            proc.stdin.close()
            if proc.wait(timeout=10) != 0:
                raise RuntimeError("fixture failed")


@contextmanager
def changed_go(old, new):
    with tempfile.TemporaryDirectory() as tmp:
        root = shutil.copytree(APPS / "go", Path(tmp) / "go")
        file = root / "internal/application/catalog.go"
        source = file.read_text()
        if source.count(old) != 1:
            raise ValueError("expected one mutation target")
        file.write_text(source.replace(old, new))
        yield root


class Catalog(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.services = Services(cls)
        cls.reference = cls.run_app(APPS / "rails")

    @classmethod
    def run_app(cls, root):
        cls.services.cache.flushdb()
        with app(root) as proc:
            records = {
                case: trace(proc, cls.services, path) for case, path in CASES.items()
            }
        return {"graphs": records}

    def test_requests(self):
        actual = self.run_app(APPS / "go")
        report = graphs(self.reference, actual, runtime=True)
        self.assertEqual(report["counts"], {"match": 4}, report)
        for key, counts, response in [
            ("cold", [3, 1, 2], [200, {"titles": ["ball", "kite"]}]),
            ("warm", [0, 0, 1], [200, {"titles": ["ball", "kite"]}]),
            ("empty", [0, 1, 2], [200, {"titles": []}]),
            ("invalid", [0, 0, 0], [422, {"error": "color"}]),
        ]:
            graph = actual["graphs"][key]
            self.assertEqual(graph["nodes"][-1]["value"], response)
            self.assertEqual([graph["coverage"][k] for k in SERVICES], counts)

    def test_hidden_changes(self):
        for old, new, layer in [
            ("enabled = 1", "enabled > 0", "mysql"),
            ('"size": 10', '"size": 20', "search"),
            ("key, 90", "key, 60", "cache"),
            ('&title, "search"', '&title, "application"', "dependencies"),
            ("enabled = 1", "enabled = 0", "response"),
        ]:
            with self.subTest(layer=layer), changed_go(old, new) as root:
                report = graphs(self.reference, self.run_app(root), runtime=True)
                row = report["endpoints"][0]
                self.assertEqual(row["endpoint"], "cold")
                self.assertEqual(row["layers"][layer]["result"], "different")
                if layer != "response":
                    self.assertEqual(row["layers"]["response"]["result"], "match")

    def record_request(self, spec, driver, argument, *, timeline=False):
        services = self.services
        script = Path(__file__).with_name(driver)
        database = shlex.join(
            [
                "docker",
                "exec",
                "-i",
                services.mysql_id,
                "sh",
                "-ec",
                'MYSQL_PWD="$MYSQL_PASSWORD" exec mysql -ureader -BNr demo',
            ]
        )
        with patch.dict(os.environ, CATALOG_PASSWORD=services.key):
            return record_cases(
                {"case": spec},
                shlex.join(
                    [
                        sys.executable,
                        str(script),
                        str(argument),
                        str(services.mysql_port),
                    ]
                ),
                database,
                redis_port=services.redis_port,
                search_port=services.port,
                timeline=timeline,
            )["case"]

    def record_cold(self, root, *, timeline=False):
        self.services.cache.flushdb()
        return self.record_request(
            {"method": "GET", "path": CASES["cold"]},
            "wire_driver.py",
            root,
            timeline=timeline,
        )

    def test_cache_invalidation_before_commit(self):
        def record(phase):
            self.services.cache.set("catalog:red", '["ball","kite"]')
            try:
                return self.record_request(
                    {"method": "DELETE", "path": "/inventory/2"},
                    "update_driver.py",
                    phase,
                    timeline=True,
                )
            finally:
                with self.services.db.cursor() as cursor:
                    cursor.execute("UPDATE inventory SET enabled=1 WHERE id=2")

        # The same item is disabled and the same key removed in either case.
        # Only the early deletion lets a reader refill the cache before COMMIT.
        expected, early = record("normal"), record("early")
        self.assertEqual(expected["http"]["body"], {"updated": 1})
        self.assertEqual(expected["state"]["inventory"]["[2]"]["after"]["enabled"], 0)
        self.assertEqual(expected["redis"]["calls"][0]["result"], 1)
        self.assertEqual(
            expected["timeline"]["events"],
            ["search", "mysql", "mysql", "mysql", "redis"],
        )
        self.assertEqual(
            early["timeline"]["events"], ["search", "mysql", "mysql", "redis", "mysql"]
        )
        report = compare_case(expected, early)
        self.assertEqual(report["result"], "different", report)
        self.assertEqual(report["impact"], "behavior")
        for layer, row in report["layers"].items():
            self.assertEqual(
                row["result"], "different" if layer == "timeline" else "match", layer
            )

    def test_missing_sql_markers(self):
        # These drivers return all SQL at the end of each request. Neither
        # emits markers at execution time, so the order cannot be inferred.
        rails = self.record_cold(APPS / "rails", timeline=True)
        go = self.record_cold(APPS / "go", timeline=True)
        report = compare_case(rails, go)
        self.assertEqual(report["result"], "unknown")
        self.assertEqual(report["layers"]["timeline"]["result"], "unknown")
        for layer in ("mysql", "redis", "search", "http"):
            self.assertEqual(report["layers"][layer]["result"], "match")

    def test_record_service_traffic(self):
        expected = self.record_cold(APPS / "rails")
        actual = self.record_cold(APPS / "go")
        report = compare_case(expected, actual)
        self.assertEqual(report["result"], "match", report)
        self.assertEqual(
            actual["http"], {"status": 200, "body": {"titles": ["ball", "kite"]}}
        )
        self.assertEqual(len(actual["mysql"]["statements"]), 3)
        for old, new, layer, path in [
            ("key, 90", "key, 60", "redis", "/calls/1/ttl_ms"),
            ("90, titles", "90, titles[:1]", "redis", "/calls/1/args/1"),
            ('"size": 10', '"size": 20', "search", "/calls/0/body/size"),
        ]:
            with self.subTest(path=path), changed_go(old, new) as root:
                report = compare_case(expected, self.record_cold(root))
                self.assertEqual(report["result"], "different", report)
                self.assertEqual(report["layers"][layer]["paths"], [path])
                self.assertEqual(report["layers"]["http"]["result"], "match")
