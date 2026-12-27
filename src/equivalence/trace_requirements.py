"""Check the evidence requested for each offline trace, independently of equality."""

import re

from .model import require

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


def _field(pointer):
    require(
        isinstance(pointer, str)
        and pointer.startswith("/")
        and not re.search(r"~(?![01])", pointer),
        "expected a JSON pointer to an observed field",
    )
    layer, *path = pointer[1:].split("/")
    require(layer in TRACE_LAYERS and path, "expected a field within a supported layer")
    return layer, tuple(key.replace("~1", "/").replace("~0", "~") for key in path)


def _present(value, path):
    # A null field is evidence of the value null. A null layer, in contrast,
    # never provides evidence, even when the caller requires only that layer.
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
            return False
    return True


class TraceRequirements:
    """Compile global and per-case requirements once, before comparing traces."""

    def __init__(self, required=(), fields=(), cases=None):
        require(
            isinstance(required, (list, tuple))
            and all(layer in TRACE_LAYERS for layer in required),
            "expected supported trace layers",
        )
        require(isinstance(fields, (list, tuple)), "expected trace field pointers")
        self.common = {layer: set() for layer in required}
        for pointer in fields:
            layer, path = _field(pointer)
            self.common.setdefault(layer, set()).add(path)

        self.cases = {}
        if cases is None:
            return
        require(isinstance(cases, dict), "expected per-case trace requirements")
        for case, names in cases.items():
            require(
                isinstance(case, str) and case and isinstance(names, list) and names,
                "expected a nonempty list of trace requirements per case",
            )
            local = {}
            for name in names:
                if name in TRACE_LAYERS:
                    local.setdefault(name, set())
                else:
                    layer, path = _field(name)
                    local.setdefault(layer, set()).add(path)
            self.cases[case] = local

    def layers(self, case):
        return self.common.keys() | self.cases.get(case, {}).keys()

    def covers(self, case, layer, value):
        local = self.cases.get(case, {})
        return value is not None and all(
            _present(value, path)
            for group in (self.common, local)
            for path in group.get(layer, ())
        )
