"""Opt-in local GET replay and offline comparison of application observations."""

import json
from decimal import Decimal, InvalidOperation
from http.client import HTTPConnection, HTTPException
from urllib.parse import urlencode

from .model import Unsupported, require
from .route_keys import route_key


def url_for(label, inputs):
    words = label.split()
    require(len(words) == 1 or words[0].upper() == "GET", "only GET can be replayed")
    path = words[-1]
    _, names = route_key("GET", path)
    for key in names.values():
        require(key in inputs, "no inferred value for a path parameter")
    parts = path.split("/")
    for key in names.values():
        parts[int(key[4:])] = str(inputs[key])
    query = urlencode({k[6:]: v for k, v in inputs.items() if k.startswith("query.")})
    return "/".join(parts) + ("?" + query if query else "")


def request(port, path):
    conn = HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        data = response.read(2_000_001)
        require(len(data) <= 2_000_000, "response too large")
        headers = {
            name: response.getheader(name)
            for name in ("Content-Type", "Location", "Cache-Control")
        }
        return {"status": response.status, "headers": headers, "body": data}
    finally:
        conn.close()


def verdict(left, right, keys):
    return {
        k: "unknown"
        if k not in left or k not in right or left[k] is None or right[k] is None
        else "match"
        if left[k] == right[k]
        else "different"
        for k in keys
    }


def replay(report, ports):
    require(len(ports) == 2 and all(0 < p < 65536 for p in ports), "invalid ports")
    for row in report["endpoints"]:
        cases = []
        for inputs in row.get("probes", []):
            try:
                path = url_for(row["endpoint"], inputs)
                a, b = [request(port, path) for port in ports]
                cases.append(verdict(a, b, ("status", "headers", "body")))
            except (OSError, HTTPException, Unsupported, UnicodeError):
                cases.append({"http": "unknown"})
        row["http"] = cases or [{"http": "unknown"}]


def load_observations(source):
    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), "duplicate observation key")
        return obj

    def number(token):
        try:
            result = Decimal(token)
        except InvalidOperation as exc:
            raise Unsupported("invalid observation number") from exc
        require(result.is_finite(), "non-finite observation")
        return result

    return json.loads(
        source, parse_float=number, parse_constant=number, object_pairs_hook=unique
    )


def observation_key(value):
    """Preserve JSON types while comparing decimals without binary rounding."""
    if isinstance(value, dict):
        return (
            "object",
            tuple((k, observation_key(v)) for k, v in sorted(value.items())),
        )
    if isinstance(value, (list, tuple)):
        return ("array", tuple(observation_key(v) for v in value))
    if isinstance(value, (float, Decimal)):
        number = Decimal(str(value))
        require(number.is_finite(), "non-finite observation")
        return ("decimal", number)
    return ("scalar", json.dumps(value, allow_nan=False))


def read_json(data):
    # JSON serialization must preserve the input, including numeric precision.
    parsed = json.loads(data)
    require(
        observation_key(load_observations(data)) == observation_key(parsed),
        "inexact JSON number",
    )
    return parsed


TRACE_LAYERS = (
    "http",
    "mysql",
    "sqlite",
    "redis",
    "search",
    "dom",
    "visual",
    "actions",
)


def observations(left, right, *, required=(), requirements=None):
    """Inputs are maps of synthetic case keys to ordered, normalized traces."""
    require(isinstance(left, dict) and isinstance(right, dict), "expected objects")
    require(
        isinstance(required, (list, tuple))
        and all(layer in TRACE_LAYERS for layer in required),
        "expected supported trace layers",
    )
    if requirements is None:
        requirements = {}
    require(
        isinstance(requirements, dict)
        and all(
            isinstance(case, str)
            and case
            and isinstance(names, list)
            and names
            and all(name in TRACE_LAYERS for name in names)
            for case, names in requirements.items()
        ),
        "expected nonempty per-case lists of supported trace layers",
    )

    # Keep true, 1 and 1.0 distinct. Missing or null layers lack evidence.
    def normalized(values):
        return {
            k: observation_key(values[k])
            for k in TRACE_LAYERS
            if values.get(k) is not None
        }

    rows = []
    for case in sorted(left.keys() | right.keys() | requirements.keys()):
        a, b = left.get(case, {}), right.get(case, {})
        require(isinstance(a, dict) and isinstance(b, dict), "expected layer objects")
        supplied = a.keys() | b.keys()
        expected = supplied.union(required, requirements.get(case, ()))
        require(expected, "no layers")
        keys = [layer for layer in TRACE_LAYERS if layer in expected]

        results = verdict(normalized(a), normalized(b), keys)
        if supplied.difference(TRACE_LAYERS):
            # Report the gap without disclosing arbitrary input keys.
            results["unsupported"] = "unknown"
        rows.append({"case": len(rows) + 1, "layers": results})
    require(rows, "no observations")
    return rows


def pixels(left, right):
    """Compare decoded pixels, ignoring image metadata."""
    try:
        from PIL import Image, ImageChops
    except ImportError:
        raise Unsupported("install the visual extra for pixel comparison") from None
    with Image.open(left) as a, Image.open(right) as b:
        require(
            not getattr(a, "is_animated", False)
            and not getattr(b, "is_animated", False),
            "expected still images",
        )
        if a.size != b.size:
            return {"result": "different", "reason": "dimensions differ"}
        diff = ImageChops.difference(a.convert("RGBA"), b.convert("RGBA"))
        channels = diff.split()
        mask = channels[0]
        for channel in channels[1:]:
            mask = ImageChops.lighter(mask, channel)
        total = mask.width * mask.height
        changed = total - mask.histogram()[0]
        return {
            "result": "different" if changed else "match",
            "pixels": total,
            "changed": changed,
        }
