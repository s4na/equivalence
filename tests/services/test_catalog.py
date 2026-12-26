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
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import pymysql
import redis
from clients import LOCAL, Clients, mysql

from equivalence.flows import compare_case
from equivalence.graphs import SERVICES, Capture, graphs
from equivalence.interventions import collect
from equivalence.reconcile import reconcile
from equivalence.recording import Sample, record_cases
from equivalence.schedule import assess, orders

APPS = Path(__file__).resolve().parents[1] / "apps"
CASES = {
    "cold": "/catalog/red",
    "warm": "/catalog/red",
    "empty": "/catalog/green",
    "invalid": "/catalog/7",
}


def start(image, port, *args, env=None):
    cid = subprocess.check_output(
        ["docker", "run", "--rm", "-d", "-p", f"{LOCAL}::{port}", *args, image],
        text=True,
        env=env,
    ).strip()
    unittest.addModuleCleanup(
        subprocess.run, ["docker", "stop", cid], stdout=subprocess.DEVNULL, timeout=40
    )
    addr = subprocess.check_output(["docker", "port", cid, str(port)], text=True)
    return cid, int(addr.strip().split(":")[-1])


class Services(Clients):
    def __init__(self):
        self.key = secrets.token_hex(18)
        with ThreadPoolExecutor(max_workers=3) as pool:
            search = pool.submit(
                start,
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
            db = pool.submit(
                start,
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
            cache = pool.submit(start, "redis:7.0-alpine", 6379)
            _, self.port = search.result()
            self.mysql_id, self.mysql_port = db.result()
            _, self.redis_port = cache.result()
        self.cache = redis.Redis(host=LOCAL, port=self.redis_port, socket_timeout=5)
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
        unittest.addModuleCleanup(self.db.close)
        unittest.addModuleCleanup(self.cache.close)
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


def setUpModule():
    # Share the same disposable stack when running both suites locally.
    ServiceTest.services = Services()


class ServiceTest(unittest.TestCase):
    def database_command(self):
        return shlex.join(
            [
                "docker",
                "exec",
                "-i",
                self.services.mysql_id,
                "sh",
                "-ec",
                'MYSQL_PWD="$MYSQL_PASSWORD" exec mysql -ureader -BNr demo',
            ]
        )


class Races(ServiceTest):
    def test_late_refill_after_commit(self):
        # Enforce each solver order with separate writer and observer
        # connections. Redis DEL is idempotent, even on the retry.
        services = self.services
        cache = services.cache
        key = "schedule:version"
        with (
            mysql(services.mysql_port, services.key) as reader,
            reader.cursor() as observer,
            services.db.cursor() as writer,
        ):

            def current():
                observer.execute("SELECT revision FROM revisions")
                return observer.fetchone()[0]

            writer.execute("CREATE TABLE revisions (revision INT)")
            writer.execute("INSERT INTO revisions VALUES (17)")
            for retry in (False, True):
                for events in orders(retry=retry):
                    for warm in (False, True):
                        with self.subTest(events=events, warm=warm):
                            writer.execute("UPDATE revisions SET revision = 17")
                            before = current()
                            cache.delete(key)
                            if warm:
                                cache.set(key, before)
                            pending = None
                            for event in events:
                                if event == "commit":
                                    services.db.begin()
                                    writer.execute("UPDATE revisions SET revision = 29")
                                    services.db.commit()
                                elif event == "read":
                                    if cache.get(key) is None:
                                        pending = current()
                                elif event == "fill":
                                    if pending is not None:
                                        cache.set(key, pending)
                                else:
                                    cache.delete(key)
                            raw = cache.get(key)
                            cached = int(raw) if raw is not None else None
                            after = current()
                            self.assertEqual((before, after), (17, 29))
                            result = assess(
                                events,
                                warm=warm,
                                retry=retry,
                                before=before,
                                after=after,
                                cached=cached,
                            )
                            self.assertEqual(
                                result, "violation" if cached == before else "match"
                            )

    def test_concurrent_service_updates(self):
        services = self.services
        services.http("PUT", "/totals", {"settings": {"number_of_replicas": 0}})
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        cases = directory / "cases.json"
        job = {"kind": "increment", "args": {}}
        cases.write_text(
            json.dumps({"add": {"jobs": [job, job], "checkpoints": ["read"]}})
        )
        driver = [sys.executable, str(Path(__file__).with_name("race_driver.py"))]
        cache, search = str(services.redis_port), str(services.port)

        def run(*args, expected):
            process = subprocess.run(
                ["equiv", *args],
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            self.assertEqual(
                process.returncode, expected, process.stdout + process.stderr
            )

        def capture(
            name, *stale, layers=("redis", "search"), database=False, retry=False
        ):
            output = directory / f"{name}.json"
            options = []
            if "redis" in layers:
                options.extend(["--redis-port", cache, "--redis-key", "tally"])
            if "search" in layers:
                options.extend(["--search-port", search, "--search-doc", "totals/1"])
            if database:
                options.extend(["--database", self.database_command()])
            db = str(services.mysql_port) if database else "-"
            run(
                "races",
                "--cases",
                cases,
                "--driver",
                shlex.join(
                    [*driver, "increment", db, *(["retry"] if retry else stale)]
                ),
                "--reset",
                shlex.join(
                    [
                        *driver,
                        "reset",
                        cache if "redis" in layers else "-",
                        search if "search" in layers else "-",
                    ]
                ),
                *options,
                "--out",
                output,
                expected=1 if stale else 0,
            )
            row = json.loads(output.read_text())["add"]
            self.assertEqual(row["result"], "conflict" if stale else "consistent")
            for mode, count in (("serial", 4), ("parallel", 2)):
                self.assertEqual(len(row[mode]), count)
                lost = stale if mode == "parallel" else ()
                for trial in row[mode]:
                    states = trial["services"]
                    self.assertEqual(set(states), set(layers))
                    if "redis" in layers:
                        self.assertEqual(
                            states["redis"]["after"]["tally"],
                            "1" if "redis" in lost else "2",
                        )
                    if "search" in layers:
                        self.assertEqual(
                            states["search"]["after"]["totals/1"],
                            {"total": 1 if "search" in lost else 2},
                        )
                    if database:
                        for event in trial["events"]:
                            self.assertEqual(len(event["mysql"]["statements"]), 1)
                    if retry:
                        calls = [
                            op
                            for event in trial["events"]
                            for op in event["services"]["search"]
                        ]
                        parallel = mode == "parallel"
                        self.assertEqual(
                            sum(op["status"] == 409 for op in calls), int(parallel)
                        )
                        self.assertEqual(
                            sorted(e["attempts"] for e in trial["events"]),
                            [1, 2] if parallel else [1, 1],
                        )
            self.assertEqual(len(row["conflicts"]), 2 if stale else 0)
            for conflict in row["conflicts"]:
                self.assertEqual(len(conflict["excluded"]), 2)
                for control in conflict["excluded"]:
                    self.assertEqual(
                        {
                            p.split("/")[2]
                            for p in control["paths"]
                            if p.startswith("/services/")
                        },
                        set(stale),
                    )
            self.assertEqual(services.cache.get("tally"), b"0")
            self.assertEqual(
                services.http("GET", "/totals/_doc/1")["_source"], {"total": 0}
            )
            return output

        baseline = capture("baseline")
        capture("optimistic", layers=("search",), retry=True)
        for stale in ((), ("redis",), ("search",), ("redis", "search")):
            with self.subTest(stale=stale):
                actual = capture("candidate" + "".join(stale), *stale)
                run(
                    "flows",
                    "--left",
                    baseline,
                    "--right",
                    actual,
                    expected=1 if stale else 0,
                )
        for layer in ("redis", "search"):
            with self.subTest(layer=layer):
                capture(layer, layer, layers=(layer,))
        with patch.dict(os.environ, CATALOG_PASSWORD=services.key):
            capture("mixed", "redis", database=True)


class Catalog(ServiceTest):
    def test_controlled_inputs_and_service_values(self):
        services = self.services
        colors = ("red", "blue", "invalid")
        document = "/catalog/_doc/1"
        spec = {
            "request": {"method": "GET", "path": "/catalog/{tone}"},
            "path": {"tone": {"type": "enum", "values": ["red", "blue"]}},
        }
        changes = {
            "/tables/inventory/1/title": ["wheel"],
            "/tables/inventory/3/title": ["wheel"],
            "/search/first/rank": [0],
            "/redis/red": ['["cached"]'],
        }

        def rows():
            with services.db.cursor() as cur:
                cur.execute("SELECT id,title,enabled FROM inventory")
                return {
                    "inventory": {
                        str(i): {"title": title, "enabled": enabled}
                        for i, title, enabled in cur.fetchall()
                    }
                }

        def read():
            cached = services.cache.mget(["catalog:" + color for color in colors])
            return {
                "tables": rows(),
                "search": {"first": services.http("GET", document)["_source"]},
                "redis": {
                    key: value.decode() if value is not None else None
                    for key, value in zip(colors, cached, strict=True)
                },
            }

        def restore(fixture):
            services.cache.flushdb()
            for key, value in fixture["redis"].items():
                if value is not None:
                    services.cache.set("catalog:" + key, value)
            with services.db.cursor() as cur:
                for key, row in fixture["tables"]["inventory"].items():
                    cur.execute(
                        "UPDATE inventory SET title=%s WHERE id=%s", (row["title"], key)
                    )
            if services.http("GET", document)["_source"] != fixture["search"]["first"]:
                services.http(
                    "PUT", document + "?refresh=true", fixture["search"]["first"]
                )

        def capture(request, fixture):
            restore(fixture)
            before = read()
            graph = trace(proc, services, request["path"])
            status, body = graph["nodes"][-1]["value"]
            raw = {
                "http": {"status": status, "body": body},
                "sql": [],
                "redis": {"calls": []},
                "search": {"calls": []},
            }
            for node in graph["nodes"]:
                kind = node["kind"]
                if kind not in SERVICES:
                    continue
                call = node["value"]
                args = call["operation"]
                if kind == "mysql":
                    raw["sql"].append(
                        {"sql": args[0].replace("%s", "?"), "args": args[1:]}
                    )
                elif kind == "cache":
                    raw["redis"]["calls"].append(
                        {"command": args[0], "args": args[1:], "result": call["result"]}
                    )
                elif kind == "search":
                    raw["search"]["calls"].append(
                        {
                            "method": "POST",
                            "path": "/catalog/_search",
                            "body": args,
                            "result": call["result"],
                        }
                    )
            return before, Sample(request, raw, before["tables"], rows()).record()

        services.cache.flushdb()
        initial = read()
        self.addCleanup(restore, initial)
        bundles = []
        for root in (APPS / "rails", APPS / "go"):
            with app(root) as proc:
                bundles.append(collect(spec, initial, changes, capture))
        result = reconcile(
            APPS / "rails", APPS / "go", "GET /catalog/:color", *bundles, trials=True
        )
        self.assertEqual(len(result["observations"]), 8)
        for row in result["observations"]:
            if bundles[0]["samples"][row["case"]][0]["record"]["request"][
                "path"
            ].endswith("%20"):
                self.assertEqual(row.get("reason"), "unresolved concrete request")
                self.assertEqual(row["result"], "unknown")
                continue
            self.assertEqual(row.get("runtime", {}).get("result"), "match", row)
            self.assertEqual(row["result"], "unknown")  # indirect service adapters
            for trial in row["trials"]:
                if trial["source"] in ("baseline", "/tables/inventory/3/title"):
                    self.assertFalse(trial.get("influence"))
                else:
                    self.assertIn("http", trial["influence"], trial)
        for side in ("rails", "go"):
            observed = result["observations"][0][side]["coverage"]["runtime_only"]
            self.assertTrue(
                {"redis", "search", "mysql"} <= {event["layer"] for event in observed}
            )

    @classmethod
    def setUpClass(cls):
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
                self.database_command(),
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


def load_tests(loader, tests, pattern):
    suite = os.environ.get("EQUIV_SERVICE_SUITE")
    if suite is None:
        return tests
    if suite not in {"catalog", "races"}:
        raise ValueError("EQUIV_SERVICE_SUITE must be catalog or races")
    selected = unittest.TestSuite(
        test
        for group in tests
        for test in group
        if isinstance(test, Races) == (suite == "races")
    )
    if not selected.countTestCases():
        raise ValueError(f"No service tests selected for {suite}")
    return selected
