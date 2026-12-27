"""Report all module measurements or check for regressions against a Git commit."""

import argparse
import json
import subprocess
import sys

from .focus import focus, show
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
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--focus", help="show a module's dependencies and callers")
    parser.add_argument(
        "--json", action="store_true", help="print focus details as JSON"
    )
    modes.add_argument("--base", help="fail on regressions against this Git revision")
    args = parser.parse_args()
    if args.json and args.focus is None:
        parser.error("--json requires --focus")
    try:
        current = measure(working_tree())
        if args.focus is not None:
            data = focus(current, args.focus)
            if args.json:
                print(json.dumps(data, sort_keys=True))
            else:
                show(data)
            return 0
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
