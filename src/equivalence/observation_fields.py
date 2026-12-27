"""Read JSON pointers without treating an explicit null as a missing field."""

import re

from .model import require

MISSING = object()


def tokens(pointer):
    require(
        isinstance(pointer, str)
        and pointer.startswith("/")
        and not re.search(r"~(?![01])", pointer),
        "expected a JSON pointer to an observed field",
    )
    return tuple(
        key.replace("~1", "/").replace("~0", "~") for key in pointer[1:].split("/")
    )


def lookup(value, path):
    for key in path:
        if isinstance(value, dict) and key in value:
            value = value[key]
        elif (
            isinstance(value, list)
            and re.fullmatch(r"0|[1-9][0-9]{0,15}", key)
            and int(key) < len(value)
        ):
            value = value[int(key)]
        else:
            return MISSING
    return value
