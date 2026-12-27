"""Measure Python sources without loading any of the packages being checked."""

import ast
from dataclasses import dataclass
from importlib.util import resolve_name
from pathlib import Path

from .graph import group_count

FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
DEFINITIONS = (*FUNCTIONS, ast.ClassDef)


@dataclass(frozen=True)
class Module:
    lines: int
    functions: dict[str, int]
    imports: set[str]
    groups: int
    path: Path


def _imports(tree: ast.Module, package: str, known: set[str]) -> set[str]:
    targets = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            targets.update(item.name for item in node.names)
        elif isinstance(node, ast.ImportFrom):
            owner = resolve_name("." * node.level + (node.module or ""), package)
            for item in node.names:
                # A package import may name a submodule or an exported value.
                child = f"{owner}.{item.name}"
                targets.add(child if child in known else owner)
    return targets & known


def _function_sizes(tree: ast.Module) -> dict[str, int]:
    sizes = {}

    def visit(node, prefix):
        if isinstance(node, DEFINITIONS):
            name = prefix + node.name
            if isinstance(node, FUNCTIONS):
                first = (
                    node.decorator_list[0].lineno
                    if node.decorator_list
                    else node.lineno
                )
                lines = node.end_lineno - first + 1
                sizes[name] = max(sizes.get(name, 0), lines)
            prefix = name + "."
        for child in ast.iter_child_nodes(node):
            visit(child, prefix)

    visit(tree, "")
    return sizes


def _groups(tree: ast.Module) -> int:
    """Approximate cohesion by name loads between top-level definitions."""
    definitions = [node for node in tree.body if isinstance(node, DEFINITIONS)]
    references = {node.name: set() for node in definitions}
    for node in definitions:
        references[node.name].update(
            child.id
            for child in ast.walk(node)
            if isinstance(child, ast.Name)
            and isinstance(child.ctx, ast.Load)
            and child.id in references
        )
    return group_count(references)


def measure(sources: dict[Path, str]) -> dict[str, Module]:
    """Resolve explicit imports against the modules present in this tree."""
    paths = {}
    for path in sources:
        module = path.relative_to("src").with_suffix("")
        if module.name == "__init__":
            module = module.parent
        name = ".".join(module.parts)
        if name in paths:
            raise ValueError(f"Ambiguous module {name}")
        paths[name] = path
    if not paths:
        raise ValueError("No Python modules under src/equivalence")

    known = set(paths)
    modules = {}
    for name, path in paths.items():
        text = sources[path]
        tree = ast.parse(text, filename=str(path))
        package = name if path.stem == "__init__" else name.rpartition(".")[0]
        modules[name] = Module(
            len(text.splitlines()),
            _function_sizes(tree),
            _imports(tree, package, known) - {name},
            _groups(tree),
            path,
        )
    return modules
