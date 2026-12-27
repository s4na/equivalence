"""Compare explicit Ruby declarations with native Go registrations in snapshots."""

import re
from pathlib import Path

import tree_sitter_ruby
from tree_sitter import Language, Parser

from .model import Unsupported, require
from .shifter_go_delivery import _all_registrations, _signature, _source
from .syntax import children, field, function_body, literal, only, text, walk

_ATTRIBUTES = {"attr_reader", "attr_writer", "attr_accessor"}
_DYNAMIC = {
    "__send__",
    "alias_method",
    "attr",
    "class_eval",
    "class_exec",
    "const_set",
    "define_method",
    "define_singleton_method",
    "delegate",
    "eval",
    "extend",
    "include",
    "instance_eval",
    "instance_exec",
    "module_eval",
    "module_exec",
    "module_function",
    "prepend",
    "public_send",
    "remove_method",
    "send",
    "undef_method",
}
_PATH = re.compile(r"(?:::)?[A-Z]\w*(?:::[A-Z]\w*)*", re.ASCII)


def _files(directory):
    # scandir errors must invalidate the inventory, not hide a subtree.
    for path in sorted(directory.iterdir()):
        require(not path.is_symlink(), "unexpected link")
        if path.is_dir():
            yield from _files(path)
        elif path.name.endswith(".rb"):
            require(path.is_file(), "expected a regular Ruby file")
            yield path


def _attributes(node, kind):
    args = children(field(node, "arguments"))
    require(
        args and field(node, "receiver") is None and field(node, "block") is None,
        "unsupported attribute declaration",
    )
    for arg in args:
        if arg.type == "simple_symbol":
            name = text(arg)[1:]
        elif arg.type == "delimited_symbol" and text(arg).startswith((":'", ':"')):
            name = text(arg)[2:-1]
        else:
            name = literal(arg)
        require(re.fullmatch(r"[a-z_]\w*", name, re.ASCII), "invalid attribute")
        if kind != "attr_writer":
            yield name
        if kind != "attr_reader":
            yield name + "="


def _check_expression(node):
    # A conditional definition, a nested def or a concern expanded into a
    # controller has no reliable owner in this direct-declaration comparison.
    for item in walk(node):
        if item.type == "identifier":
            require(
                text(item) not in _ATTRIBUTES and text(item) != "module_function",
                "unsupported implicit declaration",
            )
        require(
            item.type not in {"singleton_class", "alias", "undef"}
            and (
                item == node
                or item.type not in {"class", "module", "method", "singleton_method"}
            ),
            "nested declaration",
        )
        if item.type == "call":
            name = text(field(item, "method"))
            require(
                name not in _DYNAMIC
                and name not in _ATTRIBUTES
                and not (
                    name in {"new", "define"}
                    and text(field(item, "receiver")).removeprefix("::")
                    in {"Class", "Module", "Struct", "Data"}
                ),
                "dynamic declaration",
            )


def _collect(nodes, prefix, owners, methods):
    def add(name, static=False):
        key = (prefix, name, static)
        require(prefix and name and key not in methods, "ambiguous Ruby method")
        methods.add(key)

    for node in nodes:
        if node.type in {"class", "module"}:
            name = text(field(node, "name"))
            require(_PATH.fullmatch(name), "dynamic owner")
            if parent := field(node, "superclass"):
                require(_PATH.fullmatch(text(only(children(parent)))), "dynamic parent")
            owner = (
                name.removeprefix("::")
                if not prefix or name.startswith("::")
                else prefix + "::" + name
            )
            body = children(field(node, "body"))
            kind = node.type
            if kind == "module" and all(n.type in {"class", "module"} for n in body):
                kind = "namespace"
            require(
                owner not in owners or kind == owners[owner] == "namespace",
                "ambiguous Ruby owner",
            )
            owners[owner] = kind
            _collect(body, owner, owners, methods)
        elif node.type == "call" and text(field(node, "method")) in _ATTRIBUTES:
            for name in _attributes(node, text(field(node, "method"))):
                add(name)
        else:
            _check_expression(node)
            if node.type in {"method", "singleton_method"}:
                static = node.type == "singleton_method"
                require(
                    not static or text(field(node, "object")) == "self",
                    "ambiguous receiver",
                )
                add(text(field(node, "name")), static)


def _ruby(source):
    owners, methods = {}, set()
    app = source / "app"
    # A route-only application can have no app directory.
    if app in source.iterdir():
        require(not app.is_symlink(), "unexpected link")
        parser = Parser(Language(tree_sitter_ruby.language()))
        for path in _files(app):
            data = path.read_bytes()
            data.decode("utf8")
            root = parser.parse(data).root_node
            require(not root.has_error, "invalid Ruby source")
            _collect(children(root), "", owners, methods)
    return {name for name, kind in owners.items() if kind == "class"}, methods


def _has_body(fn):
    return any(item.type != "empty_statement" for item in function_body(fn))


def declaration_gaps(source: Path, app: Path) -> dict:
    """Count omissions only. A registered body need not behave like its source."""
    try:
        classes, methods = _ruby(source)
        functions, _ = _source(app, "actions.go")
        parents, registered = _all_registrations(functions["", "install"])
        defined = {name for name, parent in parents.items() if parent != "Module"}
        implemented = {
            key
            for key, (ident, _) in registered.items()
            if (fn := functions.get(("", ident)))
            and _signature(fn, "(c*frame,args[]any)", "any")
            and _has_body(fn)
        }
        return {
            "missing_classes": len(classes - defined),
            "missing_methods": len(methods - implemented),
        }
    except (Unsupported, OSError, ValueError, LookupError, RecursionError):
        return {"unavailable": True}
