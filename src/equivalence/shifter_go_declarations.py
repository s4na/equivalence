"""Compare Go entry-package declarations with the generated Ruby registrations."""

import re
from pathlib import Path

import tree_sitter_go
from tree_sitter import Language, Parser

from .model import Unsupported, require
from .shifter_rails_delivery import _definitions
from .shifter_rails_runtime import _members, _read
from .syntax import children, field, only, text

# Shifter selects files with go/build.MatchFile. Its build context is not
# recorded, so do not guess which platform-specific sources were selected.
_PLATFORMS = {
    "386",
    "aix",
    "amd64",
    "amd64p32",
    "android",
    "arm",
    "arm64",
    "arm64be",
    "armbe",
    "darwin",
    "dragonfly",
    "freebsd",
    "hurd",
    "illumos",
    "ios",
    "js",
    "linux",
    "loong64",
    "mips",
    "mips64",
    "mips64le",
    "mips64p32",
    "mips64p32le",
    "mipsle",
    "nacl",
    "netbsd",
    "openbsd",
    "plan9",
    "ppc",
    "ppc64",
    "ppc64le",
    "riscv",
    "riscv64",
    "s390",
    "s390x",
    "solaris",
    "sparc",
    "sparc64",
    "wasip1",
    "wasm",
    "windows",
    "zos",
}


def _owner(node):
    if node.type == "function_declaration":
        return ""
    receiver = only(children(field(node, "receiver")))
    require(
        receiver.type == "parameter_declaration"
        and len(receiver.children_by_field_name("name")) <= 1,
        "ambiguous Go receiver",
    )
    kind = field(receiver, "type")
    pointer = False
    while kind.type in {"pointer_type", "parenthesized_type"}:
        if kind.type == "pointer_type":
            require(not pointer, "invalid pointer receiver")
            pointer = True
        kind = only(children(kind))
    require(kind.type == "type_identifier", "unsupported Go receiver")
    return text(kind)


def _file(parser, path):
    # Go tests the portion before the first dot, after the first underscore.
    stem = path.name.partition(".")[0].removesuffix("_test")
    suffix = stem.partition("_")[2].split("_")[-1]
    require(suffix not in _PLATFORMS, "platform-dependent Go file")
    data = path.read_bytes()
    data.decode("utf8")
    root = parser.parse(data).root_node
    nodes = children(root)
    require(
        not root.has_error and nodes and nodes[0].type == "package_clause",
        "invalid Go source",
    )
    require(
        not any(
            re.match(r"//(?:go:build|\s*\+build)\b", text(n))
            for n in root.named_children
            if n.type == "comment" and n.end_byte <= nodes[0].start_byte
        ),
        "conditional Go source",
    )
    return text(only(children(nodes[0]))), nodes[1:]


def _signature(node, owner):
    require(field(node, "body") is not None, "external implementation")
    args = ["identifier"] if owner else []
    params = children(field(node, "parameters"))
    for i, param in enumerate(params):
        names = param.children_by_field_name("name")
        if param.type == "variadic_parameter_declaration":
            require(i + 1 == len(params) and len(names) <= 1, "invalid rest parameter")
            args.append("splat_parameter")
        else:
            require(param.type == "parameter_declaration", "invalid parameter")
            args.extend(["identifier"] * max(1, len(names)))
    return args


def _matches(fn, signature):
    if fn is None or not children(field(field(fn, "body"), "body")):
        return False
    # Omitting the list allows numbered parameters inside a Ruby lambda.
    params = field(fn, "parameters")
    return params is not None and [p.type for p in children(params)] == signature


def _declarations(source):
    parser = Parser(Language(tree_sitter_go.language()))
    package = None
    keys = {}
    for path in source.iterdir():
        if (
            path.suffix != ".go"
            or path.name.startswith((".", "_"))
            or path.name.endswith("_test.go")
            or path.is_dir()
        ):
            continue
        require(not path.is_symlink() and path.is_file(), "expected regular Go file")
        name, nodes = _file(parser, path)
        require(name != "_" and package in (None, name), "ambiguous Go package")
        package = name
        for node in nodes:
            if node.type in {"function_declaration", "method_declaration"}:
                key = _owner(node), text(field(node, "name"))
                require(key not in keys, "ambiguous Go declaration")
                keys[key] = _signature(node, key[0])
            else:
                require(
                    node.type
                    in {
                        "import_declaration",
                        "type_declaration",
                        "const_declaration",
                        "var_declaration",
                    },
                    "unexpected Go statement",
                )
    require(keys, "missing Go declarations")
    return keys


def declaration_gaps(source: Path, app: Path) -> dict:
    """Count missing names on bounded snapshots, including unused declarations."""
    try:
        initializer = only(
            [
                node
                for node in _members(_read(app, "lib/actions.rb"))
                if node.type == "method"
                and text(field(node, "name")) == "initialize_types"
            ]
        )
        registrations, _ = _definitions(initializer)
        missing = {
            key
            for key, signature in _declarations(source).items()
            if not _matches(registrations.get(key), signature)
        }
        methods = sum(bool(owner) for owner, _ in missing)
        return {
            "missing_functions": len(missing) - methods,
            "missing_methods": methods,
        }
    except (Unsupported, OSError, ValueError, LookupError, RecursionError):
        return {"unavailable": True}
