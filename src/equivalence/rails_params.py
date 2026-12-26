"""Resolve literal request paths and allowlists for Rails parameter objects."""

import re

from .discovery import children, field, literal, text
from .model import Unsupported


def name_of(node):
    if node is None:
        return None
    if node.type in ("simple_symbol", "bare_symbol", "hash_key_symbol"):
        return text(node).removeprefix(":")
    if node.type == "string":
        try:
            return literal(node)
        except Unsupported:
            pass
    return None


def options(args):
    return {
        name_of(field(a, "key")): field(a, "value") for a in args if a.type == "pair"
    }


def _expand(ctx, items, depth=0):
    for item in items:
        if item.type != "splat_argument" or depth > 4:
            yield item
            continue
        token = text(item)[1:]
        value = ctx.constant(token)
        if value and value.type == "call" and text(field(value, "method")) == "freeze":
            value = field(value, "receiver")
        if value and value.type in ("array", "symbol_array"):
            yield from _expand(ctx, children(value), depth + 1)
        else:
            ctx.gap("dynamic parameter allowlist", item)


def _label(path):
    # Reserve a single leading @ for HTTP inputs outside the parameter tree.
    name = ".".join(path)
    return "@" + name if name.startswith("@") else name


def _input(ctx, path, node):
    nested = ctx.emit("input", _label(path), node)
    wrapper = ctx.controller.json_wrapper if ctx.controller else None
    if wrapper and len(path) > 1 and path[0] == wrapper[0] and path[1] in wrapper[1]:
        # Only JSON body keys are copied, and only when the root is absent.
        # Preserve both candidate origins, even when the model column is renamed.
        flat = ctx.emit("input", _label(path[1:]), node)
        ctx.gap("JSON wrapping depends on content type and missing root", wrapper[2])
        return ctx.emit("branch", "wrap_parameters", wrapper[2], [nested, flat])
    return nested


def _members(ctx, items, path):
    for item in _expand(ctx, items):
        key = name_of(field(item, "key") if item.type == "pair" else item)
        if not key or not re.fullmatch(r"[\w-]+", key):
            ctx.gap("dynamic parameter name", item)
            continue
        value = field(item, "value")
        if value is not None:
            if name_of(value):
                members = [value]
            elif value.type in ("array", "symbol_array"):
                members = children(value)
            else:
                ctx.gap("open or dynamic parameter shape", item)
                continue
            if members and members[0].type == "array":
                members = children(members[0])
            if members:
                nested = dict(_members(ctx, members, path + [key]))
                yield key, ctx.mapping("parameter group", item, nested)
                continue
        yield key, _input(ctx, [*path, key], item)


def _lookup(ctx, node, method, source, args, env):
    keys = args if method == "dig" else args[:1]
    default = method == "fetch" and len(args) == 2
    if not keys or (method != "dig" and len(args) != 1 and not default):
        ctx.gap("unsupported attribute lookup", node)
        return ctx.emit("unknown", method, node)
    value = source
    guards = []
    for arg in keys:
        key = name_of(arg)
        if key is None or value not in ctx.fields:
            ctx.gap("dynamic or unresolved attribute path", node)
            return ctx.emit("unknown", method, node)
        guards.extend(ctx.nodes[value].get("guards", ()))
        if value in ctx.literal_keys and ctx.literal_keys[value].get(key) != (
            arg.type == "string"
        ):
            value = None
            break
        value = ctx.fields[value].get(key)
    if default:
        fallback = ctx.expr(args[1], env)
        if value is None:
            value = fallback
        elif source not in ctx.literal_keys:
            ctx.gap("optional attribute with fallback", node)
            return ctx.emit("return", method, node, [value, fallback, *guards])
    if value is None:
        ctx.gap("unresolved attribute key", node)
        return ctx.emit("unknown", method, node)
    return ctx.emit("return", method, node, [value, *guards])


def _merge(ctx, node, method, source, args, env):
    before = ctx.fields[source]
    plain = source in ctx.literal_keys
    keys = ctx.literal_keys.get(source, {}).copy()
    fields = {}
    block = field(node, "block")
    if block is not None:
        ctx.gap("unresolved hash merge block", block)
    for arg in args:
        value = ctx.expr(arg, env)
        if arg.type == "pair":
            key = field(arg, "key")
            label = name_of(key)
            if label is None:
                ctx.gap("dynamic merged attribute name", arg)
                continue
            incoming = {label: value}
            kinds = {label: key.type == "string"}
        elif value in ctx.fields:
            incoming = ctx.fields[value]
            kinds = ctx.literal_keys.get(value, {})
        else:
            ctx.gap("dynamic merged attributes", arg)
            continue
        for label, item in incoming.items():
            previous = fields.get(label, before.get(label))
            conflict = plain and label in keys and keys[label] != kinds.get(label)
            if plain and label not in kinds:
                ctx.gap("unresolved merged key type", arg)
            if conflict:
                ctx.gap("ambiguous string and symbol keys in merge", arg)
            if previous is not None and (block is not None or conflict):
                item = ctx.emit("unknown", "merge", arg, [previous, item])
            fields[label] = item
        keys.update(kinds)
    items = before | fields if method == "merge" else fields | before
    result = ctx.mapping(method, node, items)
    if plain and items.keys() == keys.keys():
        ctx.literal_keys[result] = keys
    return result


def parameters(ctx, node, method, source, args, env):
    """None means this call is not a supported parameter operation."""
    if (
        method == "fetch"
        and field(node, "block")
        and (source in ctx.fields or source in ctx.prefixes)
    ):
        ctx.gap("fetch block not evaluated", node)
    if method in ("[]", "fetch", "dig") and source in ctx.fields:
        return _lookup(ctx, node, method, source, args, env)
    if method in ("merge", "with_defaults", "reverse_merge") and source in ctx.fields:
        return _merge(ctx, node, method, source, args, env)
    if method in ("slice", "except") and source in ctx.fields:
        requested = {(name_of(n), n.type == "string") for n in args}
        if any(key is None for key, _ in requested):
            ctx.gap("dynamic parameter filter", node)
            return ctx.emit("unknown", method, node, [])
        kinds = ctx.literal_keys.get(source)
        keys = {k for k, string in requested if kinds is None or kinds.get(k) == string}
        items = {
            k: v
            for k, v in ctx.fields[source].items()
            if (k in keys) == (method == "slice")
        }
        result = ctx.mapping(method, node, items)
        if kinds is not None:
            ctx.literal_keys[result] = {k: kinds[k] for k in items if k in kinds}
        return result
    if source not in ctx.prefixes:
        return None
    path = ctx.prefixes[source]
    defaults = ctx.fallbacks.get(source, [])
    if defaults and method in (
        "permit",
        "expect",
        "[]",
        "fetch",
        "dig",
        "require",
        "key?",
        "has_key?",
    ):
        ctx.gap("parameter fallback may supply nested values", node)
    if method in ("permit", "expect"):
        items = dict(_members(ctx, args, path))
        if method == "expect":
            if len(items) != 1:
                ctx.gap("multiple or unresolved expected parameters", node)
            elif items:
                value = next(iter(items.values()))
                return ctx.emit("return", method, node, [value])
        return ctx.mapping(method, node, items)
    if method in ("with_defaults", "reverse_merge"):
        result = ctx.emit("transform", method, node, [source])
        ctx.prefixes[result] = path
        ctx.gap("parameter defaults not evaluated", node)
        return result
    if method not in ("[]", "fetch", "dig", "require", "key?", "has_key?"):
        if path:
            return None
        ctx.gap("unresolved parameter operation", node)
        return ctx.emit("unknown", method, node, [])
    keys = [name_of(n) for n in (args if method == "dig" else args[:1])]
    if not keys or not all(keys):
        ctx.gap("dynamic parameter name", node)
        return ctx.emit("unknown", method, node, [])
    path = path + keys
    # A required parameter can be consumed directly or used as the prefix
    # for a more specific lookup. Nested lookups emit only the selected path.
    value = _input(ctx, path, node)
    if method == "fetch":
        defaults = [*defaults, *(ctx.expr(n, env) for n in args[1:])]
    if method != "[]" or defaults:
        value = ctx.emit("transform", method, node, [value, *defaults])
    if defaults:
        ctx.fallbacks[value] = defaults
    ctx.prefixes[value] = path
    return value
