"""Compare one request at a time through both real store stacks in Compose."""

import argparse
import json
import re
import subprocess
import time
from base64 import b64decode, b64encode
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlencode
from uuid import uuid4

from check import Store, expect, store_port
from check_updates import edit, prices, settled
from store_flow import measure_changes, normalize

from equivalence.artifacts import output
from equivalence.cli_html import report_html
from equivalence.flows import flows
from equivalence.recording import driver, observe, with_sources
from equivalence.state import MySQLSnapshot


def request(path, member=3, method="GET", data=None):
    return {"method": method, "path": path, "member": member, "data": data}


# Start each trial with an unseen cache key. These are all eight search fields.
TRIALS = {
    "q": "pen",
    "category": "tools",
    "size": "B5",
    "ruling": "plain",
    "in_stock": "1",
    "sort": "price_asc",
    "page": 2,
    "per_page": 3,
}


def searches():
    base = {"q": "notebook", "per_page": 1}
    yield request("/products?" + urlencode(base))
    for key, value in TRIALS.items():
        yield request("/products?" + urlencode({**base, key: value}))


def scenarios():
    search = "/products?q=notebook&size=A5&ruling=grid&in_stock=1"
    return [
        *searches(),
        request("/favorites/2", method="DELETE"),
        request("/cart/items/1", 4, "DELETE"),
        request("/cart/items/2", 4, "DELETE"),
        request(search, None),
        request("/favorites/2", method="PUT"),
        request(search),
        request(search, 4),
        request("/favorites/2", method="DELETE"),
        request("/products"),
        request("/products?q=notebook&category=paper&sort=price_asc&per_page=2"),
        request("/products?q=notebook&category=paper&sort=price_asc&per_page=2&page=2"),
        request("/products?category=paper&category=%E3%80%80tools%20"),
        request("/products?q=notebook&category=tools"),
        request("/products?size=A5&ruling=grid"),
        request("/products?per_page=20&sort=price_desc"),
        request("/products?page=0"),
        request("/products?per_page=21"),
        request("/products?size=A3"),
        request("/products/1"),
        request("/products/2", None),
        request("/products/999"),
        request("/cart", None),
        request("/cart", 999),
        request("/cart/items/1", 4, "PUT", "{"),
        request("/cart/items/1", 4, "PUT", '{"quantity":"1"}'),
        request("/cart/items/1", 4, "PUT", '{"quantity":9}'),
        request("/cart/items/1", 4, "PUT", '{"quantity":1}'),
        request("/cart/items/2", 4, "PUT", '{"quantity":1}'),
        request("/cart", 4),
        request("/quote", 4),
        request("/quote?coupon=EXPIRED", 4),
        request("/quote?coupon=SAVE10", 4),
        request("/cart/items/1", 4, "DELETE"),
        request("/cart/items/2", 4, "DELETE"),
        request("/prices", 3),
        request("/prices", 5),
        request("/prices/1", 5, "PUT", '{"price":0}'),
        request("/prices/999", 5, "PUT", '{"price":1}'),
        request("/prices/1", 5, "PUT", '{"price":980}'),
        request("/prices/1", 5, "PUT", '{"price":980}'),
        request("/prices/1", 5, "PUT", '{"price":1250}'),
    ]


def both_stores(check):
    # The stores have separate schemas, Redis databases and search indices.
    # Wait for both workers before any caller starts restoring fixtures.
    with ThreadPoolExecutor(max_workers=2) as pool:
        return list(pool.map(check, ("rails", "go")))


# Keep one Compose stream open, but run a fresh client for each SQL snapshot.
# A base64 string is one JSON line, even for multiline SQL and tabular output.
SNAPSHOTS = r"""
export MYSQL_PWD=$(cat "$MYSQL_ROOT_PASSWORD_FILE")
while IFS='"' read -r _ query _; do
    rows=$(printf '%s' "$query" | base64 -d | mysql -uroot -BNr "$1" | base64 -w0)
    printf '"%s"\n' "$rows"
done
"""


def mysql_command(service, script, *options):
    return [
        "docker",
        "compose",
        "exec",
        "-T",
        "mysql",
        "bash",
        *options,
        "-c",
        script,
        "mysql",
        "store_" + service,
    ]


@contextmanager
def trace_store(service, command=None):
    if command is None:
        command = (
            ["bundle", "exec", "ruby", "trace.rb"]
            if service == "rails"
            else ["store", "-trace"]
        )
    launch = [
        "docker",
        "compose",
        "exec",
        "-T",
        "-e",
        f"TRACE_PREFIX=flow:{uuid4()}:",
        service,
        *command,
    ]

    def published_snapshot():
        # Price publication is asynchronous. Wait for the worker's committed
        # checkpoint on the same independent connection used for comparison.
        deadline = time.monotonic() + 25
        while True:
            rows = snapshot()
            checkpoint = rows["catalog_state"]["[1]"]
            if checkpoint["published"] == checkpoint["revision"]:
                return rows
            if time.monotonic() >= deadline:
                raise TimeoutError("pending price publication")
            time.sleep(0.2)

    def query(sql):
        response = send(b64encode(sql.encode()).decode())
        rows = b64decode(response, validate=True).decode()
        return [line.split("\t") for line in rows.splitlines()]

    def capture(spec):
        reader = published_snapshot if spec["path"].startswith("/prices") else snapshot
        return observe(spec, dispatch, reader)

    reader = mysql_command(service, SNAPSHOTS, "-eo", "pipefail")
    with driver(launch) as dispatch, driver(reader, timeout=30) as send:
        snapshot = MySQLSnapshot(query)
        yield capture


def review_trial(service, capture):
    spec = request("/products/4")
    baseline, repeat = capture(spec), capture(spec)
    expect(baseline.raw["http"]["body"]["review_count"], 1, "seeded count")

    def execute(sql):
        # Keep cleanup independent in case either trace driver fails.
        command = mysql_command(
            service,
            'MYSQL_PWD=$(cat "$MYSQL_ROOT_PASSWORD_FILE") exec mysql -uroot -BNr "$1"',
        )
        subprocess.run(command, input=sql, text=True, check=True, timeout=30)

    # A conflicting ID must fail the INSERT before we enter the cleanup block.
    execute(
        "INSERT INTO reviews (id, product_id, rating, body) VALUES (10004, 4, 5, 'Source trial');"
    )
    try:
        trial = (capture(spec), capture(spec))
    finally:
        execute(
            "DELETE FROM reviews WHERE id=10004 AND product_id=4 AND body='Source trial';"
        )
    return with_sources(baseline, repeat, [trial], adapter=normalize)


def run(requests, directory, rails_command=None, *, trials=False):
    def record_store(service):
        command = rails_command if service == "rails" else None
        with trace_store(service, command) as capture:
            rows = [capture(spec) for spec in requests]
            if trials:
                review = review_trial(service, capture)
        records = {}
        for index, (spec, row) in enumerate(zip(requests, rows, strict=True), 1):
            name = f"{index:03} {spec['method']} {spec['path']}"
            records[name] = row.record(normalize)
        if trials:
            base, *others = list(records.values())[: 1 + len(TRIALS)]
            for key, trial in zip(TRIALS, others, strict=True):
                measure_changes(base, trial, key)
            records[f"{len(rows) + 1:03} GET /products/4 (review count)"] = review
        if directory:
            output(
                directory / f"{service}.raw.json",
                json.dumps([row.raw for row in rows], indent=2),
            )
            output(directory / f"{service}.json", json.dumps(records, indent=2))
        return records

    pair = both_stores(record_store)
    report = flows(*pair)
    if directory:
        output(directory / "report.json", json.dumps(report, indent=2))
        output(directory / "index.html", report_html(report, pair))
    return report


def regressions(directory):
    cases = [
        ("/products?q=FIELD", ["params", "search"]),
        ("/products?q=notebook", ["search"]),
        ("/products/3", ["mysql"]),
        ("/products/4", ["links"]),
        ("/products?size=A5&ruling=grid&in_stock=1", []),
        ("/products/3", []),
    ]
    code = Path(__file__).with_name("flow_mutations.rb").read_text()
    report = run(
        [request(path) for path, _ in cases],
        directory,
        ["bundle", "exec", "ruby", "-e", code],
    )
    for row, (_, expected) in zip(report["observations"], cases, strict=True):
        layers = row["layers"]
        expect(layers["http"]["result"], "match", row["case"])
        different = [k for k, v in layers.items() if v["result"] != "match"]
        expect(different, expected, row["case"])
        expect(row["result"], "different" if expected else "match", row["case"])
        print(row["case"], row["result"], *different)


def check_store(directory):
    port = store_port()
    stores = [Store(name, port) for name in ("rails", "go")]
    expect(prices(), (1250, 1250), "use isolated stores with the seeded prices")
    left, right = map(settled, stores)
    expect(left, right, "starting revisions")
    try:
        report = run(scenarios(), directory, trials=True)
    finally:
        # A failed capture may stop before the final price restoration.
        saved = prices()
        for store, price in zip(stores, saved, strict=True):
            if price != 1250:
                edit(store, 1250)
    expect(saved, (1250, 1250), "stored prices before cleanup")
    if set(report["counts"]) == {"match"}:
        for store in stores:
            expect(settled(store), left + 2, "two committed price changes")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out", type=Path, help="new directory for local observations and reports"
    )
    parser.add_argument(
        "--mutations", action="store_true", help="also check equal-HTTP regressions"
    )
    parser.add_argument(
        "--get", action="append", help="only compare these store GET paths, in order"
    )
    parser.add_argument(
        "--member", type=int, help="synthetic member ID for --get (default 3)"
    )
    args = parser.parse_args()
    if args.get:
        if args.mutations or not all(
            re.fullmatch(
                r"/(?:products(?:/[0-9]+)?|cart|quote|prices)(?:\?[^#\s]*)?", path
            )
            for path in args.get
        ):
            parser.error(
                "use --get with local store GET paths only, without --mutations"
            )
    elif args.member is not None:
        parser.error("--member requires --get")
    if args.out:
        args.out.mkdir(mode=0o700, parents=True)
    if args.get:
        member = 3 if args.member is None else args.member
        report = run([request(path, member) for path in args.get], args.out)
    else:
        report = check_store(args.out)
    print("Store request flows", dict(report["counts"]))
    if args.out:
        print(args.out / "index.html")
    for row in report["observations"]:
        if row["result"] != "match":
            print(row["case"], row.get("reason", ""))
            for key, layer in row["layers"].items():
                if layer["result"] != "match":
                    print(key, layer)
    if "different" in report["counts"]:
        return 1
    if "unknown" in report["counts"]:
        return 2
    if args.mutations:
        regressions(args.out / "mutations" if args.out else None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
