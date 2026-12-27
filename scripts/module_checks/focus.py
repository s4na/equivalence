"""Show the contracts to inspect around one Python module."""

from .graph import reachable, reverse
from .metrics import Module


def focus(modules: dict[str, Module], name: str) -> dict:
    if name not in modules:
        raise ValueError(f"Unknown module {name!r}")
    selected = modules[name]
    imports = {key: module.imports for key, module in modules.items()}
    callers = reverse(imports)
    return {
        "name": name,
        "file": str(selected.path),
        "lines": selected.lines,
        "groups": selected.groups,
        "functions": selected.functions,
        "imports": sorted(imports[name]),
        "imported_by": sorted(callers[name]),
        "dependencies": sorted(reachable(imports, name) - {name}),
        "dependents": sorted(reachable(callers, name) - {name}),
    }


def show(data: dict) -> None:
    print(f"{data['name']}: lines={data['lines']} groups={data['groups']}")
    print(f"  {data['file']}")
    for label, direct, all_names in (
        ("Dependencies", "imports", "dependencies"),
        ("Callers", "imported_by", "dependents"),
    ):
        print(
            f"{label}: {len(data[direct])} direct, "
            f"{len(data[all_names])} reachable in report"
        )
        for name in data[direct]:
            print(f"  {name}")
