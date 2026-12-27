"""Load observed JSON and compare values without losing numeric precision."""

import json
from decimal import Decimal, InvalidOperation

from .model import Unsupported, require


def load_observations(source):
    """Keep exact decimal values and reject duplicate keys in observed traces."""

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
    """Reject values that ordinary JSON serialization would round."""
    parsed = json.loads(data)
    require(
        observation_key(load_observations(data)) == observation_key(parsed),
        "inexact JSON number",
    )
    return parsed
