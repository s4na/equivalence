"""Generate synthetic requests from small, explicitly bounded field domains."""

import json
import re
from itertools import combinations, product, zip_longest
from urllib.parse import quote, urlencode

from .model import require

_MISSING = object()
_TOKEN = re.compile(r"\{([A-Za-z_][A-Za-z_0-9]*)\}")


def _domain(field):
    require(isinstance(field, dict), "expected a field definition")
    kind = field.get("type")
    if kind == "integer":
        require(
            field.keys() <= {"type", "value", "min", "max"}, "invalid integer field"
        )
        low, high = field.get("min"), field.get("max")
        base = field.get("value", low)
        require(
            all(type(v) is int for v in (low, high, base)) and low <= base <= high,
            "expected integer min, max and an in-range value",
        )
        return base, [low, high, low - 1, high + 1, low + 1, high - 1, "invalid"]
    if kind == "boolean":
        base = field.get("value", True)
        require(
            field.keys() <= {"type", "value"} and type(base) is bool,
            "invalid boolean field",
        )
        return base, [not base, "invalid"]
    require(
        kind in ("string", "enum") and field.keys() <= {"type", "value", "values"},
        "invalid field type or options",
    )
    values = field.get("values", ["x"] if kind == "string" else None)
    require(
        isinstance(values, list)
        and 1 <= len(values) <= 32
        and all(type(v) is str for v in values),
        "expected 1 to 32 example strings",
    )
    base = field.get("value", values[0])
    require(
        type(base) is str and (kind != "enum" or base in values),
        "invalid string or enum value",
    )
    invalid = "invalid"
    while invalid in values:
        invalid += "_"
    return base, [*values, invalid, " ", ""]


def _text(value):
    return str(value).lower() if type(value) is bool else str(value)


def _options(section, field):
    base, options = _domain(field)
    if section == "path":
        # Keep each value inside its original path segment.
        require(base not in ("", ".", ".."), "invalid path value")
        options = [v for v in options if v not in ("", ".", "..")]
    else:
        options.append(_MISSING)
        if section == "body":
            options.append(None)
        else:
            other = next(v for v in options if v != base)
            options.extend([(base, other), (other, base)])
    return list(dict.fromkeys([base, *options]))


def _render(request, fields):
    path, query, body = {}, [], {}
    for (section, name), value in fields.items():
        if value is _MISSING:
            continue
        if section == "path":
            path[name] = quote(_text(value), safe="")
        elif section == "query":
            for item in value if isinstance(value, tuple) else (value,):
                query.append((name, _text(item)))
        else:
            body[name] = value
    route = _TOKEN.sub(lambda match: path[match[1]], request["path"])
    result = {**request, "path": route + ("?" + urlencode(query) if query else "")}
    if any(section == "body" for section, _ in fields):
        result["data"] = json.dumps(body, separators=(",", ":"), ensure_ascii=False)
    return result


def _variations(domains):
    yield {}
    for key, values in domains.items():
        for value in values[1:]:
            yield {key: value}
    # Give each pair a turn before offering a second combination for any pair.
    pairs = list(combinations(domains, 2))
    variants = [product(domains[a][1:], domains[b][1:]) for a, b in pairs]
    for batch in zip_longest(*variants):
        for pair, values in zip(pairs, batch, strict=True):
            if values is not None:
                yield dict(zip(pair, values, strict=True))


def generate(spec, *, singles_only=False):
    """Emit baseline, one-field and two-field cases, preserving driver options."""
    require(
        isinstance(spec, dict)
        and spec.keys() <= {"request", "path", "query", "body", "max_cases"},
        "invalid case specification",
    )
    request = spec.get("request")
    require(
        isinstance(request, dict)
        and isinstance(request.get("method"), str)
        and re.fullmatch("[A-Z]+", request["method"]),
        "expected a request with an uppercase method",
    )
    route = request.get("path")
    require(
        isinstance(route, str)
        and re.fullmatch(r"/(?!/)[^?#\\\s]*", route)
        and not re.search("[{}]", _TOKEN.sub("", route)),
        "expected a local path template without a query or fragment",
    )
    require(
        not spec.get("body") or request.get("data") is None,
        "use either a generated body or fixed request data",
    )
    domains = {}
    for section in ("path", "query", "body"):
        fields = spec.get(section, {})
        require(
            isinstance(fields, dict)
            and all(isinstance(key, str) and key for key in fields)
            and len(fields) + len(domains) <= 32,
            "expected named fields (at most 32 in total)",
        )
        for name in sorted(fields):
            domains[section, name] = _options(section, fields[name])
    require(
        domains and set(_TOKEN.findall(route)) == set(spec.get("path", {})),
        "provide at least one field and define every path placeholder",
    )
    limit = spec.get("max_cases", 256)
    singles = 1 + sum(len(v) - 1 for v in domains.values())
    require(
        type(limit) is int and singles <= limit <= 4096,
        f"max_cases must cover {singles} baseline and single-field cases, up to 4096",
    )
    baseline = {key: values[0] for key, values in domains.items()}
    cases = {}
    for index, variation in enumerate(_variations(domains)):
        label = " + ".join(f"{part}.{key}" for part, key in variation) or "baseline"
        cases[f"{index:04} {label}"] = _render(request, baseline | variation)
        if len(cases) == limit or (singles_only and len(cases) == singles):
            break
    return cases
