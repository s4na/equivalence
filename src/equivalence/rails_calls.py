"""Resolve calls after evaluating their receiver and arguments exactly once."""

import re
from typing import NamedTuple

from tree_sitter import Node

from .discovery import field
from .rails_builders import build_record
from .rails_callbacks import validate
from .rails_collections import (
    array_call,
    block_call,
    collection_call,
    unresolved_container,
)
from .rails_params import name_of
from .rails_presenters import reflected_name, route_arguments
from .rails_search import search_operation


class Call(NamedTuple):
    """Keep the argument syntax paired with the graph nodes it produced."""

    node: Node
    name: str
    source: int | None
    args: list[Node]
    values: list[int | None]

    @property
    def block(self):
        return field(self.node, "block")


def dispatch(ctx, env, call):
    """A resolved method can return None. Only NotImplemented allows a fallback."""
    node, name, source, args, values = call
    block = call.block
    info = ctx.index.model(ctx.types[source]) if source in ctx.types else None
    result = collection_call(ctx, env, call)
    if result is not NotImplemented:
        return result
    if info and ctx.record_receiver(source):
        if name in info.methods:
            return ctx.invoke(name, info.methods[name], env, args, values, source)
        if not args and not block:
            if name in info.delegates or name in ("to_key", "to_param"):
                return ctx.read_attribute(source, name, node, env)
            if name == "presence":
                return _record_presence(ctx, source, info, node)
    if info and name == "public_send" and len(values) == 1 and not block:
        reader = reflected_name(ctx, values[0])
        if reader in info.reflections and reader not in info.private:
            return ctx.read_attribute(source, reader, node, env)

    result = array_call(ctx, call)
    if result is not NotImplemented:
        return result
    if source in ctx.types and name in (
        "[]",
        "read_attribute",
        "_read_attribute",
        "read_attribute_before_type_cast",
        "read_attribute_for_database",
    ):
        key = name_of(args[0]) if len(args) == 1 else None
        if key is not None and ctx.record_receiver(source):
            return ctx.property(source, key, node)
        ctx.gap("unresolved record attribute lookup", node)
        return ctx.emit("unknown", name, node, [source, *values])
    if block:
        return block_call(ctx, env, call)
    search = search_operation(ctx, node, name, source, args, values)
    if search is not None:
        return search
    if source in ctx.fields or source in ctx.elements:
        return unresolved_container(ctx, call)
    if field(node, "receiver") is None and source is None:
        result = _controller(ctx, env, call)
        if result is not NotImplemented:
            return result
    if source in ctx.types:
        result = _model(ctx, env, call, info)
        if result is not NotImplemented:
            return result
    return _transform(ctx, env, call)


def _controller(ctx, env, call):
    node, name, _, args, values = call
    # The library stores the relation behind @page.records. Like an
    # explicit assignment, this cannot establish which rows were paged.
    if (
        name == "set_page_and_extract_portion_from"
        and name not in ctx.assigns
        and ctx.controller
        and name not in ctx.controller.methods
        and args
        and args[0].type != "pair"
        and all(
            a.type == "pair" and name_of(field(a, "key")) in ("per_page", "ordered_by")
            for a in args[1:]
        )
        and _geared_pagination(ctx.root)
    ):
        key = ctx.inferred_assignments[name] = "@page"
        # Page selection controls membership, not column values.
        if "current_page_param" not in ctx.controller.methods:
            page = ctx.emit("input", "page", node)
        else:
            page = ctx.invoke(
                "current_page_param",
                ctx.controller.methods["current_page_param"],
                env,
                [],
                [],
            )
        guard = ctx.emit("guard", "pagination", node, [page, *values[1:]])
        values = [values[0], guard]
    elif name in ctx.assigns:
        key = ctx.assigns[name]
    else:
        key = None
    if key:
        ctx.gap("assumed helper assignment: " + name, node)
        env[key] = ctx.emit("binding", key, node, values)
        return env[key]
    if ctx.controller and name in ctx.controller.methods:
        return ctx.invoke(name, ctx.controller.methods[name], env, args, values)
    return NotImplemented


def _geared_pagination(root):
    """Check for the library without loading Bundler or evaluating a Gemfile."""
    lock = root / "Gemfile.lock"
    if lock.is_symlink() or not lock.is_file():
        return False
    with lock.open("rb") as stream:
        data = stream.read(1024 * 1024)
    return bool(re.search(rb"(?m)^    geared_pagination \([0-9][^\r\n)]*\)\r?$", data))


def _model(ctx, env, call, info):
    node, name, source, args, values = call
    if info and name in info.class_methods:
        if not args and ctx.record_receiver(source):
            return ctx.read_attribute(source, name, node, env)
        kind, decl = info.class_methods[name]
        if kind == "method":
            return ctx.invoke(name, decl, env, args, values, source)
        if kind == "scope":
            body = ctx.invoke(name, decl, env, args, values, source)
            value = ctx.emit("scope", name, node, [source, body])
            ctx.types[value] = ctx.types[source]
            if body in ctx.many:
                ctx.many.add(value)
            return value
        if kind == "enum" and info.record and not args:
            column, _ = info.enums[name]
            result = ctx.operation("where", decl, source, [], [])
            ctx.queries[-1]["enum"] = {column: name}
            return ctx.emit("scope", name, node, [result])
        ctx.gap("unresolved named scope: " + name, decl)
        return ctx.emit("unknown", name, node, [source, *values])
    if (
        info
        and info.record
        and name in ("build", "new")
        and not ctx.record_receiver(source)
    ):
        return build_record(ctx, info, name, node, source, args, values)
    query = (
        ctx.operation(name, node, source, args, values)
        if info and info.record
        else None
    )
    if query is not None:
        return query
    if info and name in info.methods:
        return ctx.invoke(name, info.methods[name], env, args, values, source)
    if info and not args and (name in info.delegates or name in ("to_key", "to_param")):
        return ctx.read_attribute(source, name, node, env)
    if info and info.record and name == "valid?" and not args:
        return validate(ctx, info, source, node)
    if info and info.record and name == "presence" and not args:
        # Associations and elements of a relation can supply typed
        # receivers even without an explicit record lookup.
        return _record_presence(ctx, source, info, node)
    return NotImplemented


def _record_presence(ctx, source, info, node):
    # Active Support returns the same object when present. A wrapper
    # shares its column writes even if the alias predates the update.
    if any(
        name in info.methods or name in info.delegates
        for name in ("present?", "blank?", "empty?")
    ):
        ctx.gap("custom record presence check", node)
    return ctx.emit("wrapper", "presence", node, [source])


def _transform(ctx, env, call):
    node, name, source, args, values = call
    # Kernel conversion functions use their argument, not implicit self.
    if (
        name in ("Array", "String", "Integer", "Float")
        and not field(node, "receiver")
        and len(args) == 1
    ):
        return ctx.emit("transform", name, node, values)
    if (
        source is not None
        and not args
        and name
        not in ("to_i", "to_s", "strip", "downcase", "upcase", "to_f", "presence")
    ):
        return ctx.property(source, name, node)
    if source is None and (name == "url_for" or name.endswith(("_url", "_path"))):
        values = route_arguments(ctx, name, values, node, env)
    if name not in (
        "url_for",
        "to_s",
        "to_i",
        "to_f",
        "strip",
        "split",
        "downcase",
        "upcase",
        "presence",
        "[]",
        "fetch",
        "include?",
        "dig",
    ) and not name.endswith(("_url", "_path")):
        ctx.gap("unresolved call: " + name, node)
    result = ctx.emit("transform", name, node, [source, *values])
    if name == "split" and source is not None:
        guard = ctx.emit("guard", "split size", node, [result])
        parts = ctx.emit("transform", "parts", node, [result, guard])
        ctx.elements[parts] = (result,)
        return parts
    return result
