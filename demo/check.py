"""Exercise the two running stores with reserved synthetic members 3 and 4."""

import argparse
import json
import subprocess
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlencode

SEARCH = "/products?q=notebook&category=paper&per_page=2"


def store_port():
    # Keep the HTTP client and any Compose exec probes on the same project.
    binding = subprocess.check_output(
        ["docker", "compose", "port", "web", "80"], text=True
    ).strip()
    host, _, port = binding.rpartition(":")
    if host != "127.0.0.1":
        raise ValueError("Expected a local store on IPv4 loopback")
    return int(port)


def expect(actual, expected, step):
    # Python's plain equality considers True and 1 equal.
    if json.dumps(actual, sort_keys=True) != json.dumps(expected, sort_keys=True):
        raise AssertionError(f"{step}: expected {expected!r}, got {actual!r}")


class Store:
    def __init__(self, app, port):
        self.app = app
        self.port = port
        self.trace = {}

    def call(self, path, *, member=3, method="GET", data=None, status=200, cache=None):
        headers = {"X-Member-Id": str(member)} if member is not None else {}
        if data is not None:
            headers["Content-Type"] = "application/json"
        conn = HTTPConnection("127.0.0.1", self.port, timeout=15)
        step = f"{len(self.trace) + 1:02} {method} {path}"
        try:
            conn.request(method, f"/{self.app}{path}", data, headers)
            response = conn.getresponse()
            body = json.loads(response.read())
        finally:
            conn.close()
        expect(response.status, status, f"{self.app} {step} {body}")
        if cache:
            expect(response.getheader("X-Cache"), cache, step)
        self.trace[step] = {"http": {"status": response.status, "body": body}}
        return body

    def reset(self):
        # Do not touch the browser's two accounts.
        for member in (3, 4):
            self.call("/favorites/1", member=member, method="DELETE")
            for line in self.call("/cart", member=member)["items"]:
                self.call(f"/cart/items/{line['id']}", member=member, method="DELETE")
        self.trace.clear()

    def catalog(self, initial_cache):
        page = self.call(SEARCH, member=None, cache=initial_cache)
        expect([item["id"] for item in page["items"]], [1, 2], "search order")
        expect(page["total"], 3, "total before pagination")
        self.call("/favorites/1", method="PUT")
        self.call("/favorites/1", method="PUT")
        for member, liked in [(3, True), (4, False), (None, False)]:
            hits = self.call(SEARCH, member=member, cache="HIT")
            expect(hits["items"][0]["favorite"], liked, "member on a cache hit")
        detail = self.call("/products/1")
        expect(detail["related_ids"], [2, 5], "related products")
        expect([r["rating"] for r in detail["reviews"]], [5, 4], "reviews")
        self.call("/favorites/1", method="DELETE")
        expect(self.call("/products/1")["favorite"], False, "removed favorite")
        more = self.call(SEARCH + "&page=2")
        expect([item["id"] for item in more["items"]], [5], "page two")
        expect(self.call("/products?q=notebook&category=tools")["items"], [], "filter")
        padded = urlencode({"category": "　tools　"})
        expect(self.call("/products?" + padded)["total"], 3, "Unicode whitespace")
        self.call("/products?page=0", status=422)
        self.call("/products/999", status=404)
        self.call("/cart", member=None, status=401)
        self.call("/cart", member=999, status=401)

    def cards(self):
        ordered = SEARCH + "&sort=price_asc"
        page = self.call(ordered)
        expect([x["id"] for x in page["items"]], [5, 2], "rank survives SQL")
        expect(page["total"], 3, "price sort total")
        expect(self.call(ordered + "&page=2")["items"][0]["id"], 1, "last page")
        self.call(SEARCH, cache="HIT")
        expect(self.call(ordered, cache="HIT"), page, "sort is part of the cache key")

        for query, ids in [
            ("sort=price_desc", [1, 2, 5]),
            ("size=A5&ruling=grid", [1, 2]),
            ("size=A5&ruling=grid&in_stock=1", [2]),
            ("size=A5&ruling=plain&in_stock=1", [1]),
            ("size=B5&ruling=plain", []),
            ("ruling=grid&in_stock=1", [1, 2]),
            ("in_stock=1&sort=price_asc", [2, 1]),
        ]:
            result = self.call("/products?q=notebook&" + query)
            expect([x["id"] for x in result["items"]], ids, query)
            expect(result["total"], len(ids), "count per product")

        for invalid in ("size=A3", "ruling=0", "in_stock=yes", "sort=cost"):
            self.call("/products?" + invalid, status=422)

        cards = self.call("/products?per_page=20")["items"]
        expect(len(cards), 9, "all cards")
        expect(
            [x["engraving"] for x in cards[:4]], [True, False, True, False], "overrides"
        )
        expect([x["review_count"] for x in cards[:5]], [2, 1, 1, 1, 0], "review counts")
        for card in cards:
            detail = self.call(f"/products/{card['id']}")
            expect({k: detail[k] for k in card}, card, "list vs detail")
            expect(len(detail["reviews"]), card["review_count"], "reviews")
            expect(sum(v["stock"] for v in card["variants"]), card["stock"], "stock")

        self.call("/prices", member=None, status=401)
        self.call("/prices", status=403)
        self.call("/prices/1", method="PUT", data='{"price":1}', status=403)
        self.call("/prices/999", member=5, method="PUT", data='{"price":1}', status=404)
        for value in (0, -1, 100001, True, "5", 1.5, None):
            self.call(
                "/prices/1",
                member=5,
                method="PUT",
                data=json.dumps({"price": value}),
                status=422,
            )

    def update(self, product, quantity, member=3, status=200):
        return self.call(
            f"/cart/items/{product}",
            method="PUT",
            member=member,
            data=json.dumps({"quantity": quantity}),
            status=status,
        )

    def quote(self, expected, *, member=3, coupon=False):
        keys = (
            "subtotal",
            "member_discount",
            "coupon_discount",
            "tax",
            "shipping",
            "total",
        )
        path = "/quote?coupon=SAVE10" if coupon else "/quote"
        expect(
            self.call(path, member=member), dict(zip(keys, expected, strict=True)), path
        )

    def cart_and_quote(self):
        self.quote((0, 0, 0, 0, 0, 0))
        self.update(1, 1)
        self.update(1, 4)
        for invalid in (0, -1, 100, "2", True, 1.5, None):
            self.update(1, invalid, status=422)
        self.call("/cart/items/1", method="PUT", data="{", status=422)
        self.update(1, 9, status=409)
        self.update(5, 1, status=409)
        expect(self.call("/cart")["subtotal"], 5000, "failed writes leave cart alone")
        self.quote((5000, 0, 0, 500, 0, 5500))
        self.quote((5000, 0, 500, 450, 500, 5450), coupon=True)
        self.call("/quote?coupon=EXPIRED", status=422)
        self.quote((0, 0, 0, 0, 0, 0), member=4)
        self.update(2, 1, member=4)
        self.update(1, 1, member=4)
        self.quote((2230, 111, 211, 190, 500, 2598), member=4, coupon=True)
        self.update(1, 5, member=4)
        self.quote((7230, 361, 500, 636, 0, 7005), member=4, coupon=True)
        self.call("/cart/items/1", method="DELETE")
        expect(self.call("/cart")["items"], [], "removed item")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out", type=Path, help="new directory for equiv traces inputs"
    )
    parser.add_argument(
        "--initial-cache",
        choices=["MISS", "HIT"],
        help="expect this first X-Cache header",
    )
    args = parser.parse_args()
    if args.out:
        args.out.mkdir(mode=0o700, parents=True)
    port = store_port()
    rails, go = (Store(app, port) for app in ("rails", "go"))
    for store in (rails, go):
        store.reset()
    for store in (rails, go):
        store.catalog(args.initial_cache)
        store.cards()
        store.cart_and_quote()
        if args.out:
            (args.out / f"{store.app}.json").write_text(
                json.dumps(store.trace, indent=2)
            )
    expect(list(go.trace), list(rails.trace), "request sequence")
    for step, expected in rails.trace.items():
        expect(go.trace[step], expected, step)
    print(f"Rails and Go matched on {len(rails.trace)} HTTP responses.")


if __name__ == "__main__":
    main()
