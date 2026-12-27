"""Gate increases beyond review limits and newly cyclic import edges."""

from .graph import cycle_edges
from .metrics import Module

FILE_LINES = 500
FUNCTION_LINES = 100
IMPORTS = 8


def exceeded(modules: dict[str, Module]) -> dict[str, tuple[int, int]]:
    violations = {}
    for name, module in modules.items():
        if module.lines > FILE_LINES:
            violations[f"{name} lines"] = (module.lines, FILE_LINES)
        if len(module.imports) > IMPORTS:
            violations[f"{name} imports"] = (len(module.imports), IMPORTS)
        for function, lines in module.functions.items():
            if lines > FUNCTION_LINES:
                violations[f"{name}:{function} lines"] = (lines, FUNCTION_LINES)
    return violations


def cycles(modules: dict[str, Module]) -> set[tuple[str, str]]:
    return cycle_edges({name: module.imports for name, module in modules.items()})


def regressions(base: dict[str, Module], current: dict[str, Module]) -> list[str]:
    previous = exceeded(base)
    errors = []
    for key, (value, limit) in sorted(exceeded(current).items()):
        if key not in previous or value > previous[key][0]:
            prior = f", was {previous[key][0]}" if key in previous else ""
            errors.append(f"{key} = {value} (limit {limit}{prior})")
    for source, target in sorted(cycles(current) - cycles(base)):
        errors.append(f"New cycle edge {source} -> {target}")
    return errors
