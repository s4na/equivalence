"""Check the evidence requested for each offline trace, independently of equality."""

from .model import require
from .observation_fields import MISSING, lookup, tokens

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
    layer, *path = tokens(pointer)
    require(layer in TRACE_LAYERS and path, "expected a field within a supported layer")
    return layer, tuple(path)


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
            lookup(value, path) is not MISSING
            for group in (self.common, local)
            for path in group.get(layer, ())
        )
