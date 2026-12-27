"""Resolve one conventional Rails declaration without loading the application."""

import re
from pathlib import Path

import tree_sitter_ruby
from tree_sitter import Language, Parser

from .discovery import children, field, literal, text, walk
from .inventory import (
    _DECLARATIONS,
    _FILE_LIMIT,
    _VERBS,
    _match_verbs,
    _scope_args,
    _symbol,
    route_pattern,
    ruby_declaration,
    validate_wrappers,
)
from .model import Unsupported, require
from .rails_index import singularize


def _name(node):
    return (
        _symbol(node)
        if node is not None and node.type == "simple_symbol"
        else literal(node)
    )


def _path_defaults(value):
    names = set()
    for item in children(value):
        label, val = field(item, "key"), field(item, "value")
        require(
            item.type == "pair"
            and label.type in ("simple_symbol", "hash_key_symbol")
            and val is not None,
            "unsupported route default",
        )
        name = text(label).removeprefix(":")
        require(name not in names, "duplicate route default")
        names.add(name)
        if name == "format" and text(val) == ":json":
            continue
        require(
            name not in ("format", "controller", "action"),
            "unsupported route default",
        )
        if val.type not in ("integer", "true", "false"):
            _name(val)
    return names - {"format"}


def _options(nodes, path_defaults):
    options = {}
    for node in nodes:
        key = text(field(node, "key")).removeprefix(":")
        require(key not in options, "duplicate route option")
        value = field(node, "value")
        require(value is not None, "dynamic route option")
        options[key] = value
        if key == "defaults" and value.type == "hash":
            path_defaults.update(_path_defaults(value))
            continue
        require(
            key not in ("constraints", "defaults", "format"),
            "unsupported route conditions",
        )
    return options


def _plural(name):
    # Conventional English names only. Applications with custom inflections
    # can specify their controller explicitly.
    if name.endswith(("ss", "sh", "ch", "x", "status", "alias")):
        return name + "es"
    if re.search(r"[^aeiou]y$", name):
        return name[:-1] + "ies"
    return name if name.endswith("s") else name + "s"


def _resource(kind, args, options):
    name = _name(args[0])
    if "controller" in options:
        controller = _name(options["controller"])
    else:
        controller = name if kind == "resources" else _plural(name)
    param = _name(options["param"]) if "param" in options else "id"
    require(re.fullmatch(r"[a-z_]\w*", param), "unsupported resource parameter")
    return controller, param


def _target(kind, args, controller, path_defaults):
    root = kind == "root"
    first = args[0]
    options = _options(
        args if root and first.type == "pair" else args[1:], path_defaults
    )
    target = options.get("to")
    if root and first.type == "string":
        require("to" not in options, "duplicate root target")
        target = first
    elif not root and first.type == "pair":
        require("to" not in options, "duplicate route target")
        target = field(first, "value")
    if target is not None:
        require(
            not ({"controller", "action"} & options.keys()), "ambiguous route target"
        )
        owner, _, action = literal(target).partition("#")
        return owner, action
    if "controller" in options:
        controller = _name(options["controller"])
    action = _name(options["action"]) if "action" in options else _name(first)
    return controller, action


def _resolve(call, scopes, method, path, action):
    modules = []
    controller = None
    slots = {}
    path_defaults = set()
    for i, (kind, args, on) in enumerate(scopes):
        options = _options(
            _scope_args(args)[1] if kind == "scope" else args[1:], path_defaults
        )
        if "module" in options:
            modules.append(_name(options["module"]))
        elif kind == "namespace":
            modules.append(_name(args[0]))
        if kind in ("namespace", "scope"):
            require("controller" not in options, "unsupported controller scope")
            continue
        controller, param = _resource(kind, args, options)
        if kind == "resources" and on != "collection":
            if on != "member":
                parent = _name(options.get("as", args[0]))
                param = f"{singularize(parent)}_{param}"
            slots[f":parent_{i}"] = ":" + param

    kind = text(field(call, "method"))
    args = children(field(call, "arguments"))
    if kind in ("resource", "resources"):
        options = _options(args[1:], path_defaults)
        if "module" in options:
            modules.append(_name(options["module"]))
        controller, param = _resource(kind, args, options)
        slots[":id"] = ":" + param
    else:
        controller, action = _target(kind, args, controller, path_defaults)
    require(
        controller and re.fullmatch(r"[a-z_]\w*", action), "unsupported route action"
    )
    owner = (
        controller[1:]
        if controller.startswith("/")
        else "/".join([*modules, controller])
    )
    require(
        re.fullmatch(r"[a-z_]\w*(/[a-z_]\w*)*", owner), "unsupported controller name"
    )
    path = "/".join(slots.get(part, part) for part in path.split("/"))
    _, params = route_pattern(method, path, "ruby")
    # Literal defaults for required segments are overwritten by path captures.
    # Unrelated defaults would add inputs the trace does not model.
    require(path_defaults <= params.keys(), "unsupported route default")
    return {
        "controller": owner,
        "action": action,
        "params": list(params),
        "line": call.start_point.row + 1,
        "pattern": method + " " + path,
    }


def _match(pattern, path):
    expected = pattern.split("/")
    supplied = path.split("/")
    if expected[-1].startswith("*"):
        if len(supplied) < len(expected) or not supplied[-1]:
            return False
        supplied = supplied[: len(expected) - 1]
        expected = expected[:-1]
    if len(expected) != len(supplied):
        return False
    for token, value in zip(expected, supplied):
        if token == value:
            continue
        prefix, sep, _ = token.partition(":")
        if (
            not sep
            or value.startswith("*")
            or value.endswith("...}")
            or not value.startswith(prefix)
            or value == prefix
        ):
            return False
    return True


def _may_shadow(call, method, path):
    """Exclude only declarations with a provably different verb or path."""
    verb = text(field(call, "method"))
    args = children(field(call, "arguments"))
    options = {text(field(a, "key")).lstrip(":"): field(a, "value") for a in args[1:]}
    if verb in _VERBS and "via" not in options and verb.upper() != method:
        return False
    if verb == "match":
        try:
            if method not in _match_verbs(args):
                return False
        except Unsupported:
            pass  # An unknown verb list may include this method.
    # A scope, conditional declaration or engine may supply its own prefix.
    if not args or verb not in _VERBS | {"match"}:
        return True
    if call.parent.type not in ("body_statement", "block_body"):
        return True
    owner = call.parent.parent.parent
    if text(field(owner, "method")) != "draw":
        return True
    try:
        first = args[0]
        pattern = _name(field(first, "key") if first.type == "pair" else first)
        pattern = "/" + pattern.lstrip("/")
        route_pattern(method, pattern, "ruby")
    except Unsupported:
        return True
    return _match(pattern, path)


def resolve_route(root: Path, endpoint: str, wrappers=()):
    """Return a conventional static target, rejecting ambiguous declarations."""
    validate_wrappers(wrappers)
    require(
        not ({"controller", "constraints", "defaults"} & set(wrappers)),
        "unsupported route context",
    )
    root = Path(root)
    source = root / "config/routes.rb"
    require(
        not any(p.is_symlink() for p in (root, source.parent, source))
        and source.is_file(),
        "expected a regular Rails route file",
    )
    with source.open("rb") as f:
        data = f.read(_FILE_LIMIT + 1)
    require(len(data) <= _FILE_LIMIT, "route file size limit exceeded")
    try:
        data.decode("utf8")
    except UnicodeDecodeError:
        raise Unsupported("unsupported route encoding") from None
    tree = Parser(Language(tree_sitter_ruby.language())).parse(data)
    require(not tree.root_node.has_error, "route syntax error")

    parts = endpoint.split("?", 1)[0].split()
    require(len(parts) in (1, 2), "expected METHOD /path")
    method = parts[0].upper() if len(parts) == 2 else "GET"
    path = parts[-1]
    # Accept the inventory's anonymous placeholders as well as named ones.
    route_pattern(
        method,
        "/".join(
            f"{p}slot{i}" if p.endswith(":") or p == "*" else p
            for i, p in enumerate(path.split("/"))
        ),
    )
    candidates = []
    unsupported = []
    for call in walk(tree.root_node):
        if call.type != "call" or text(field(call, "method")) not in _DECLARATIONS:
            continue
        try:
            scopes, paths = ruby_declaration(call, wrappers)
            # An unsupported pattern may still intercept this request.
            for verb, url, _ in paths:
                if verb == method:
                    route_pattern(method, url, "ruby")
        except Unsupported:
            unsupported.append(call)
            continue
        matches = [
            (url, action)
            for verb, url, action in paths
            if method == verb and _match(url, path)
        ]
        if not matches:
            continue
        # A standard resource registers /new ahead of the /:id route.
        url, action = min(matches, key=lambda pair: pair[0].count(":"))
        candidates.append((call, scopes, method, url, action))
    require(candidates, "no supported route for this endpoint")
    # Rails yields a resource's block before registering its standard actions.
    # Ordering by the end of a declaration preserves this nested precedence.
    first = min(candidates, key=lambda candidate: candidate[0].end_byte)
    route = _resolve(*first)
    for other in candidates:
        if other is first:
            continue
        # Journey uses registration order, even if a later path is more
        # specific. For a concrete literal and ordinary required captures,
        # the first route wins. Do not infer precedence for formats, globs,
        # controller substitutions or overlapping sets of dynamic segments.
        if (
            len(candidates) == 2
            and other[3] == path
            and re.fullmatch(r"(?:/[\w-]+)+", path)
            and re.fullmatch(r"(?:/:?[\w-]+)+", first[3])
            and route["params"]
            and not {"controller", "action", "format"}.intersection(route["params"])
        ):
            later = _resolve(*other)
            route["shadowed_literal_line"] = later["line"]
            continue
        require(
            _match(other[3], first[3]) and not _match(first[3], other[3]),
            "ambiguous Rails route",
        )
    # Keep the candidate for inspection even when we cannot prove priority.
    for call in unsupported:
        if call.end_byte < first[0].end_byte and _may_shadow(call, method, path):
            route["possible_shadow_line"] = call.start_point.row + 1
            break
    return route
