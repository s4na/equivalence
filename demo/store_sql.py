"""Recognize the demo's SQL only, projecting joins and preloads onto row scopes.

Treat an unfamiliar predicate, projection or join as unsupported. In particular,
do not fall back to comparing just table names if two queries look similar.
"""

import re


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _normalize(statement):
    _require(
        isinstance(statement, dict) and isinstance(statement.get("sql"), str),
        "missing SQL",
    )
    sql, args = statement["sql"], statement.get("args")
    _require(isinstance(args, list) and sql.count("?") == len(args), "SQL bind count")

    # The only text predicate in this catalog is an alphabetic category.
    # Retain case and type. This representation is never executed.
    values = iter(args)

    def token(match):
        if match[0] != "?":
            return match[0] if match[0].startswith("'") else match[0].lower()
        value = next(values)
        if type(value) is int:
            return str(value)
        if isinstance(value, str) and re.fullmatch("[a-zA-Z]+", value):
            return f"'{value}'"
        raise ValueError("unsupported SQL bind")

    sql = re.sub(r"`([a-zA-Z_]+)`", r"\1", sql)
    sql = re.sub(r"'[a-zA-Z]+'|[a-zA-Z_]+|\?", token, sql)
    sql = " ".join(sql.split()).replace("!=", "<>")
    sql = re.sub(r" *(,|=|<>|\() *", r"\1", sql).replace(" )", ")")
    # Rails qualifies columns even for a single-table read.
    table = re.search(r"(?:from|update|into) ([a-z_]+)", sql)
    if table and " join" not in sql:
        sql = re.sub(r"\b" + table[1] + r"\.", "", sql)
    return sql


def _ids(predicate, field, *, unique=False):
    # LIMIT 1 is redundant only when equality fixes the complete primary key.
    limit = r"(?: limit 1)?" if unique else ""
    single = re.fullmatch(re.escape(field) + r"=([0-9]+)" + limit, predicate)
    if single:
        return [int(single[1])]
    multiple = re.fullmatch(
        re.escape(field) + r" in\(([0-9]+(?:,[0-9]+)*)\)", predicate
    )
    if multiple:
        return sorted(set(map(int, multiple[1].split(","))))
    raise ValueError("unsupported ID predicate")


def _ordered(predicate, field):
    order = " order by " + field
    if not predicate.endswith((order, order + " asc")):
        raise ValueError("unsupported SQL ordering")
    return predicate.removesuffix(" asc").removesuffix(order)


# The product card reads one row per variant. A joined brand is selected by
# the returned foreign key, while a preload binds that key in a second query.
_CARD = (
    r"select p\.id,p\.name,p\.category,p\.price,p\.stock,f\.product_id is not null,"
    r"b\.name,coalesce\(p\.engraving,b\.engraving\),coalesce\(r\.total,0\),"
    r"v\.size,v\.ruling,v\.stock,p\.brand_id,p\.engraving is null "
    r"from products p join brands b on b\.id=p\.brand_id "
    r"join variants v on v\.product_id=p\.id "
    r"left join favorites f on f\.product_id=p\.id and f\.member_id=([0-9]+) "
    r"left join\(select product_id,count\(\*\) as total from reviews group by product_id\) r "
    r"on r\.product_id=p\.id"
)


def _read(sql, missing_product, brands):
    source, _, predicate = sql.partition(" where ")
    if card := re.fullmatch(_CARD, source):
        ids = _ids(_ordered(predicate, "v.id"), "p.id")
        if missing_product:
            return {"products": ids}
        _require(
            isinstance(brands, dict)
            and set(brands) == set(map(str, ids))
            and all(type(v) is int for v in brands.values()),
            "missing brand keys for joined products",
        )
        result = {
            "products": ids,
            "brands": sorted(set(brands.values())),
            "variants": ids,
            "review_counts": ids,
        }
        # Guests cannot match a favorite under the store's foreign key.
        if member := int(card[1]):
            result["favorites"] = {"member_id": member, "product_ids": ids}
        return result

    if source in (
        (
            "select cart_items.product_id,cart_items.quantity,products.price from cart_items "
            "inner join products on products.id=cart_items.product_id"
        ),
        "select c.product_id,c.quantity,p.price from cart_items c join products p on p.id=c.product_id",
    ):
        prefix = "cart_items." if "inner join" in source else "c."
        member = _ordered(predicate, prefix + "product_id")
        if match := re.fullmatch(re.escape(prefix) + r"member_id=([0-9]+)", member):
            return {"cart_items": {"member_id": int(match[1])}}

    if source == "select id from products":
        related = re.fullmatch(
            r"category='([a-zA-Z]+)' and id<>([0-9]+) order by id(?: asc)? limit ([0-9]+)",
            predicate,
        )
        if related:
            return {
                "related": {
                    "category": related[1],
                    "exclude": int(related[2]),
                    "limit": int(related[3]),
                }
            }

    if source == "select * from variants":
        return {"variants": _ids(_ordered(predicate, "id"), "product_id")}
    if source in ("select * from reviews", "select rating,body from reviews"):
        ids = _ids(_ordered(predicate, "id"), "product_id")
        # Rails derives the detail count from the same ordered collection.
        return {"reviews": ids, "review_counts": ids}
    if (
        source
        == "select count(*) as count_all,product_id as reviews_product_id from reviews"
        and predicate.endswith(" group by product_id")
    ):
        # Rails can still issue a grouped count when search returns no IDs.
        where = predicate.removesuffix(" group by product_id")
        return {} if where == "1=0" else {"review_counts": _ids(where, "product_id")}
    if source in (
        "select product_id from favorites",
        "select 1 as one from favorites",
    ) and (match := re.fullmatch(r"member_id=([0-9]+) and (.+)", predicate)):
        return {
            "favorites": {
                "member_id": int(match[1]),
                "product_ids": _ids(match[2], "product_id", unique=True),
            }
        }

    if source in (
        "select * from catalog_state",
        "select revision from catalog_state",
    ) and predicate.endswith(" for update"):
        locked = _ids(predicate.removesuffix(" for update"), "id", unique=True)
        _require(locked == [1], "unsupported price lock")
        return {"price_lock": locked}
    if lookup := re.fullmatch(r"select ([a-z*,]+) from ([a-z_]+)", source):
        projection, table = lookup.groups()
        allowed = {
            "members": ("*", "tier"),
            "products": ("*", "stock", "price"),
            "brands": ("*",),
            "catalog_state": ("*", "published", "revision,published"),
        }
        if projection in allowed.get(table, ()):
            return {table: _ids(predicate, "id", unique=True)}
    raise ValueError("unsupported store SELECT")


def _write(sql):
    if match := re.fullmatch(
        r"delete from (favorites|cart_items) where member_id=([0-9]+) and product_id=([0-9]+)",
        sql,
    ):
        return {
            "op": "delete",
            "table": match[1],
            "member_id": int(match[2]),
            "product_id": int(match[3]),
        }
    if match := re.fullmatch(
        r"update (products|catalog_state) set (price|revision)=([0-9]+) where id=([0-9]+)",
        sql,
    ):
        _require(
            (match[1], match[2])
            in {("products", "price"), ("catalog_state", "revision")},
            "unsupported SQL update",
        )
        return {
            "op": "update",
            "table": match[1],
            match[2]: int(match[3]),
            "id": int(match[4]),
        }
    insert = re.fullmatch(
        r"insert into (favorites|cart_items)\(([a-z_,]+)\) values\(([0-9,]+)\)"
        r"(?: as ([a-z_]+))? on duplicate key update (.+)",
        sql,
    )
    if not insert:
        raise ValueError("unsupported store write")
    table, columns, raw, alias, conflict = insert.groups()
    fields = columns.split(",")
    row = dict(zip(fields, map(int, raw.split(",")), strict=True))
    keys = {"member_id", "product_id"}
    if table == "cart_items":
        keys.add("quantity")
        valid = conflict == (
            f"quantity={alias}.quantity" if alias else f"quantity={row.get('quantity')}"
        )
    else:
        valid = any(conflict in (f"{k}={k}", f"{k}={row.get(k)}") for k in keys)
    if set(row) != keys or len(fields) != len(keys) or not valid:
        raise ValueError("unsupported upsert")
    return {"op": "upsert", "table": table, **row}


def scopes(statements, *, missing_product=False, brands=None):
    """Return comparable read scopes and ordered writes for a single request."""
    _require(isinstance(statements, list), "missing SQL statements")
    result = {}
    for statement in statements:
        sql = _normalize(statement)
        if sql.startswith("select "):
            for table, scope in _read(sql, missing_product, brands).items():
                if result.setdefault(table, scope) != scope:
                    raise ValueError("inconsistent SQL scopes")
        else:
            result.setdefault("writes", []).append(_write(sql))
    # Go locks before validating the product and price. Compare the lock when
    # there was an edit, without making the validation order part of the API.
    if "writes" not in result:
        result.pop("price_lock", None)
    return result
