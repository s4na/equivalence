"""Exercise known changes on an isolated Compose project with the seeded prices."""

import json
import subprocess
import time
from pathlib import Path

from check import Store, expect, store_port

from equivalence.runtime import observations

EDITOR = 5
RANKED = "/products?q=notebook&sort=price_asc"


def compose(service, *args, stdin=None):
    return subprocess.run(
        ["docker", "compose", "exec", "-T", service, *args],
        input=stdin,
        stdout=subprocess.PIPE,
        check=True,
        text=True,
    ).stdout


def prices():
    # Observe the actual commit independently of the APIs.
    rows = compose(
        "mysql",
        "sh",
        "-c",
        "MYSQL_PWD=$(cat /docker-entrypoint-initdb.d/root.password) mysql -uroot -Nse "
        '"SELECT a.price,b.price FROM store_rails.products a JOIN store_go.products b '
        'ON a.id=b.id WHERE a.id=1"',
    )
    left, right = rows.split()
    return int(left), int(right)


def edit(store, price):
    return store.call(
        "/prices/1", member=EDITOR, method="PUT", data=json.dumps({"price": price})
    )


def settled(store):
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        state = store.call("/prices", member=EDITOR)
        if state["published"] == state["revision"]:
            return state["revision"]
        time.sleep(0.2)
    raise TimeoutError(f"{store.app} did not publish the pending revision")


def verdict(case, left, right, **expected):
    row = observations({case: left}, {case: right})[0]
    expect(row["layers"], expected, case)
    print(case, row["layers"])


def rank(store, expected, cache=None):
    items = store.call(RANKED, cache=cache)["items"]
    expect([x["id"] for x in items], expected, f"{store.app} search rank")


def known_changes(go):
    changes = Path(__file__).with_name("mutations.rb").read_text()
    cases = json.loads(compose("rails", "bundle", "exec", "ruby", stdin=changes))
    for name in ("baseline", "refactor", "order", "filter", "override"):
        sample = cases[name]
        body = go.call(sample["path"])
        expect(sample["http"]["status"], 200, name)
        changed = sample["http"]["body"]
        if name == "order":
            expect([x["id"] for x in changed["items"]], [1, 2, 5], name)
        if name == "filter":
            expect([x["id"] for x in changed["items"]], [1, 2], name)
        if name == "override":
            expect(changed["engraving"], True, name)
        verdict(
            name,
            {"http": sample["http"]},
            {"http": {"status": 200, "body": body}},
            http="match" if name in ("baseline", "refactor") else "different",
        )

    # Both price edits return the same success, but only Go actually saved it.
    body = edit(go, 600)
    left, right = prices()
    expect((left, right), (1250, 600), "rollback vs commit")
    verdict(
        "write",
        {"http": cases["write"]["http"], "mysql": left},
        {"http": {"status": 200, "body": body}, "mysql": right},
        http="match",
        mysql="different",
    )
    return body


def main():
    port = store_port()
    rails, go = stores = [Store(app, port) for app in ("rails", "go")]
    expect(prices(), (1250, 1250), "use an isolated store with the seeded prices")
    base = settled(rails)
    expect(settled(go), base, "starting revisions")
    for store in stores:
        rank(store, [5, 2, 1])
        rank(store, [5, 2, 1], "HIT")
    try:
        committed = known_changes(go)
        expect(rails.call("/products/1")["price"], 1250, "rolled back")
        expect(go.call("/products/1")["price"], 600, "committed")
        expect(settled(rails), base, "rollback did not enqueue a change")
        expect(edit(rails, 600), committed, "retry after rollback")
        for store in stores:
            expect(edit(store, 600), committed, "idempotent edit")
            expect(settled(store), base + 1, "one publication")
            rank(store, [1, 5, 2], "MISS")
            rank(store, [1, 5, 2], "HIT")
            edit(store, 980)
            expect(settled(store), base + 2, "tie")
            rank(store, [5, 1, 2], "MISS")
            # No wait between edits. The worker may publish both, or coalesce them.
            edit(store, 800)
            edit(store, 500)
            expect(settled(store), base + 4, "latest revision")
            rank(store, [1, 5, 2], "MISS")
        expect(prices(), (500, 500), "committed prices")
    finally:
        for store in stores:
            edit(store, 1250)
    for store in stores:
        settled(store)
        rank(store, [5, 2, 1])
    print("Restored both catalogs and checked search after publication.")


if __name__ == "__main__":
    main()
