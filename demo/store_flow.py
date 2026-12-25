"""Translate the store probes into comparable fields without matching source names."""

import json
from urllib.parse import parse_qs, urlsplit

from equivalence.flows import changes

if __package__:
    from .store_sql import scopes
else:
    from store_sql import scopes

FILTERS = ("q", "category", "size", "ruling", "in_stock", "sort", "page", "per_page")


def search_body(value):
    """Conjunctions commute. Sort priority, nested boundaries and ranges do not."""
    if isinstance(value, list):
        return [search_body(v) for v in value]
    if not isinstance(value, dict):
        return value
    result = {k: search_body(v) for k, v in value.items()}
    boolean = result.get("bool")
    if isinstance(boolean, dict) and isinstance(boolean.get("filter"), list):
        filters = boolean["filter"]
        if filters:
            filters.sort(key=lambda v: json.dumps(v, sort_keys=True))
        else:
            del boolean["filter"]
    return result


def measure_changes(baseline, trial, field):
    """Record actual field changes under a single input variation on a cold cache."""
    if any(
        row["issues"] or row["redis"].get("outcome") != "MISS"
        for row in (baseline, trial)
    ):
        trial["issues"]["links"] = ["incomplete cold search pair"]
        return
    trial["links"]["vary." + field] = [
        pointer
        for layer in ("params", "search", "mysql", "assembly", "http")
        for pointer in changes(baseline[layer], trial[layer], "/" + layer)
    ]


def normalize(spec, raw):
    url = urlsplit(spec["path"])
    path = url.path
    method = spec["method"]
    http = raw["http"]
    status = http["status"]
    ok = status == 200
    detail = path.startswith("/products/")
    params = raw["params"]
    steps = raw["steps"].copy()
    links = raw["links"].copy()
    issues = {}

    def need(layer, obj, *keys):
        missing = [key for key in keys if key not in obj]
        if missing:
            issues.setdefault(layer, []).extend(missing)

    try:
        mysql = scopes(
            raw.get("sql"),
            missing_product=detail and status == 404,
            brands=steps.get("brands"),
        )
    except ValueError as exc:
        mysql = {}
        issues["mysql"] = [str(exc)]

    redis = steps.pop("redis", {})
    if "redis.ttl" in steps:
        redis = {**redis, "ttl": steps.pop("redis.ttl")}
    search = {}
    if "search.query" in steps:
        search["query"] = search_body(steps.pop("search.query"))
    if "search.result" in steps:
        search["result"] = steps.pop("search.result")

    # A missing observation on a reached branch is not an empty operation.
    need("params", params, "member_id")
    if spec["member"] is not None and spec["member"] > 0:
        need("mysql", mysql, "members")
        if status != 401:
            need("assembly", steps, "member.tier")
    if "members" in mysql:
        links["mysql.members"] = ["member_id"]
    if "favorites" in mysql:
        links["mysql.favorites"] = ["member_id", "mysql.products"]
    if "cart_items" in mysql:
        links["mysql.cart_items"] = ["member_id"]
    if "id" in params:
        need("mysql", mysql, "products")
        links["mysql.products"] = ["id"]
    if method in ("PUT", "DELETE") and status not in (401, 403, 404):
        need("params", params, "id")
        if path.startswith("/cart/") and method == "PUT":
            need("params", params, "quantity")
            if status in (200, 409):
                need("assembly", steps, "stock")
        if path.startswith("/prices/"):
            need("params", params, "price")
            if ok:
                need("assembly", steps, "price.previous")
                need("links", links, "price", "revision")
        if ok and (
            "price" not in params or params["price"] != steps.get("price.previous")
        ):
            need("mysql", mysql, "writes")
    for index, write in enumerate(mysql.get("writes", [])):
        fields = {
            "member_id": "member_id",
            "product_id": "id",
            "quantity": "quantity",
            "price": "price",
        }
        for field, source in fields.items():
            if field in write:
                links[f"mysql.writes.{index}.{field}"] = [source]

    if ok and path == "/products":
        need("params", params, *FILTERS)
        need("mysql", mysql, "catalog_state")
        need("assembly", steps, "catalog", "products")
        need("links", links, "items", "page", "per_page", "total")
        need("redis", redis, "outcome", "published")
        if redis.get("outcome") == "MISS":
            need("redis", redis, "ttl")
            need("search", search, "query", "result")
            need("search", search.get("result", {}), "ids", "total")
            links["catalog"] = ["search.result"]
        elif redis.get("outcome") == "HIT":
            links["catalog"] = ["redis"]
        else:
            issues["redis"] = ["missing cache outcome"]
            issues["search"] = ["unknown cache branch"]
        need("assembly", steps.get("catalog", {}), "ids", "total")
        if steps.get("catalog", {}).get("ids"):
            need("mysql", mysql, "products")
            links["mysql.products"] = ["catalog.ids"]
    if ok and detail:
        need("params", params, "id")
        need("assembly", steps, "products")
        need("mysql", mysql, "reviews", "related")
        need("links", links, "reviews", "related_ids")
    if ok and (detail or (path == "/products" and steps.get("products"))):
        need("assembly", steps, "brands")
        need("mysql", mysql, "products", "brands", "variants", "review_counts")
        if params.get("member_id") is not None:
            need("mysql", mysql, "favorites")
        for field in (
            "id",
            "name",
            "category",
            "price",
            "stock",
            "brand",
            "review_count",
            "favorite",
            "variants",
        ):
            need("links", links, "product." + field)
        for card in steps.get("products", []):
            need("links", links, f"product.{card['id']}.engraving")
    if ok and (path.startswith("/cart") or path == "/quote"):
        need("mysql", mysql, "cart_items")
        need("assembly", steps, "cart.rows")
        need("links", links, "cart.line_total", "subtotal")
    if path == "/quote" and status != 401:
        need("params", params, "coupon")
        if ok:
            need("assembly", steps, "quote.net")
            need(
                "links",
                links,
                "quote.net",
                "member_discount",
                "coupon_discount",
                "tax",
                "shipping",
                "total",
            )
    if ok and path.startswith("/favorites/"):
        need("links", links, "favorite")
    if ok and path == "/prices":
        need("mysql", mysql, "catalog_state")
        need("links", links, "revision", "published")
    if status >= 500:
        issues["assembly"] = ["incomplete execution"]

    # Links inferred from a service observation cannot be checked if that
    # observation was incomplete. A missing SQL parser is not a link change.
    if issues:
        issues.setdefault("links", ["incomplete source observations"])

    return {
        "request": {**spec, "query": parse_qs(url.query, keep_blank_values=True)},
        "params": params,
        "redis": redis,
        "search": search,
        "mysql": mysql,
        "assembly": steps,
        "links": links,
        "http": http,
        "issues": issues,
    }
