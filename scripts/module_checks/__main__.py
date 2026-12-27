"""Report all module measurements or check for regressions against a Git commit."""

import argparse
import subprocess
import sys

from .graph import reverse
from .metrics import Module, measure
from .policy import cycles, exceeded, regressions
from .sources import committed, working_tree


def report(modules: dict[str, Module]) -> None:
    callers = reverse({name: module.imports for name, module in modules.items()})
    print("lines  longest  out   in  groups  module")
    for name in sorted(modules, key=lambda key: (-modules[key].lines, key)):
        module = modules[name]
        longest = max(module.functions.values(), default=0)
        print(
            f"{module.lines:5}  {longest:7}  {len(module.imports):3}  "
            f"{len(callers[name]):3}  {module.groups:6}  {name}"
        )
    for key, (value, limit) in sorted(exceeded(modules).items()):
        print(f"{key} = {value} (limit {limit})")
    for source, target in sorted(cycles(modules)):
        print(f"Cycle edge {source} -> {target}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", help="fail on regressions against this Git revision")
    args = parser.parse_args()
    try:
        current = measure(working_tree())
        if args.base is None:
            report(current)
            return 0
        errors = regressions(measure(committed(args.base)), current)
    except (
        OSError,
        ValueError,
        SyntaxError,
        ImportError,
        subprocess.CalledProcessError,
    ) as error:
        print(f"Module check failed: {error}", file=sys.stderr)
        return 2
    if errors:
        print("\n".join(errors))
        return 1
    print(f"Checked {len(current)} modules. No regressions.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
