"""Normalize syntax candidates without changing symbolic endpoint discovery."""

import re

from .model import require
from .route_keys import route_key
from .syntax import children, field, text

_GO_PREFIX = re.compile(r"([A-Za-z0-9_~@-]+)\{([A-Za-z_][A-Za-z0-9_]*)\}")


def route_pattern(method, path, language=None, *, go_prefixes=False):
    """Keep prefix and tail captures distinct from whole-segment slots."""
    parts = path.split("/")
    marks = {}
    for i, part in enumerate(parts[1:], 1):
        if language != "go" and (
            match := re.fullmatch(r"([\w~@!+,=-]+):([a-zA-Z_]\w*)", part)
        ):
            parts[i] = ":" + match[2]
            marks[i] = match[1] + ":"
        elif (
            language == "go" and go_prefixes and (capture := _GO_PREFIX.fullmatch(part))
        ):
            parts[i] = "{" + capture[2] + "}"
            marks[i] = capture[1] + ":"
        elif i == len(parts) - 1 and (
            match := re.fullmatch(r"\*([a-zA-Z_]\w*)|\{([a-zA-Z_]\w*)\.\.\.\}", part)
        ):
            require(
                language != "go" if match[1] else language != "ruby",
                "unsupported tail capture",
            )
            parts[i] = ":" + match[1] if match[1] else "{" + match[2] + "}"
            marks[i] = "*"
        elif re.fullmatch(r"[\w.~@!+,=-]+", part) and part not in (".", ".."):
            # A concrete request can also contain a literal prefix.
            parts[i] = "literal"
            marks[i] = part
    # Reuse the ordinary segment and duplicate-name checks without widening
    # the path syntax accepted by the symbolic endpoint comparison.
    key, params = route_key(method, "/".join(parts), language)
    normalized = key.split("/")
    for i, mark in marks.items():
        normalized[i] = mark
    return "/".join(normalized), params


def ruby_paths(call, paths, empty_tails):
    """Only verified Go root tails can use a generated optional Ruby wildcard."""
    for method, path, _ in paths:
        if empty_tails and method in empty_tails and path.startswith(("/*", "/(*")):
            tail, handler = empty_tails[method]
            options = [
                text(option) for option in children(field(call, "arguments"))[1:]
            ]
            binding = f'to: bind.call("{method}", "{tail}", "{handler}", '
            require(
                path == "/(" + tail[1:] + ")"
                and sum(value.startswith(binding) for value in options) == 1
                and "format: false" in options
                and f'defaults: {{ {tail[2:]}: "" }}' in options,
                "inconsistent optional root tail",
            )
            path = tail
        yield method, path


def go_key(pattern, *, prefixes=False):
    match = re.fullmatch(r"([A-Z]+)[ \t]+(/\S*)", pattern)
    require(match, "expected literal method and path")
    # The literal ServeMux pattern "/" matches an entire subtree. Only
    # "/{$}" asserts an exact root match.
    require(match[2] != "/", "unbounded root prefix")
    path = "/" if match[2] == "/{$}" else match[2]
    return route_pattern(match[1], path, "go", go_prefixes=prefixes)[0]


def _route_binding(handler):
    if (
        handler.type == "call_expression"
        and text(field(handler, "function")) == "withDefaults"
    ):
        args = children(field(handler, "arguments"))
        if not (
            len(args) == 2
            and args[1].type == "composite_literal"
            and text(field(args[1], "type")) == "map[string]string"
        ):
            return False
        handler = args[0]
    if handler.type != "call_expression" or text(field(handler, "function")) != "bind":
        return False
    args = children(field(handler, "arguments"))
    return (
        len(args) == 1
        and args[0].type == "composite_literal"
        and text(field(args[0], "type")) == "Route"
    )


def _rails_style(statement, pattern):
    """Only skip the literal metadata generated between style and registration."""
    previous = statement.prev_named_sibling
    digits = re.fullmatch(
        r'mux\.digits = \[\]string\{("[A-Za-z_]\w*"(?:, "[A-Za-z_]\w*")*)\}',
        text(previous),
        re.ASCII,
    )
    if digits:
        names = [key[1:-1] for key in digits[1].split(", ")]
        segments = set(text(pattern)[1:-1].split("/")[1:])
        if len(set(names)) != len(names) or any(
            name == "format" or "{" + name + "}" not in segments for name in names
        ):
            return False
        previous = previous.prev_named_sibling
    if re.fullmatch(
        r'mux\.extension = "(?:[A-Za-z0-9_]+(?:\|[A-Za-z0-9_]+)*)?"', text(previous)
    ):
        previous = previous.prev_named_sibling
    return text(previous) in ('mux.style = "rails"', 'mux.style = "rails-no-format"')


def shifter_handles(top):
    """Only the generated custom router treats a prefix before {name} as a capture."""
    if not top.named_child_count:
        return set()
    first = top.named_child(0)
    if first.type != "comment" or not first.text.startswith(
        b"// Code generated by Shifter."
    ):
        return set()
    declarations = children(top)
    if not declarations or text(declarations[0]) != "package shifted":
        return set()
    if not any(
        decl.type == "method_declaration"
        and text(field(decl, "receiver")) == "(mux *router)"
        and text(field(decl, "name")) == "Handle"
        for decl in declarations
    ):
        return set()
    bindings = [
        decl
        for decl in declarations
        if decl.type == "function_declaration" and text(field(decl, "name")) == "Bind"
    ]
    if len(bindings) != 1:
        return set()
    body = children(field(bindings[0], "body"))
    if len(body) != 1 or body[0].type != "statement_list":
        return set()
    # Only direct registrations in this function, on its locally built mux,
    # can use this grammar. Other files, nested scopes and calls stay ordinary.
    handles = set()
    ready = False
    for stmt in children(body[0]):
        if stmt.type == "short_var_declaration" and text(stmt) == "mux := &router{}":
            ready = True
        if not ready or stmt.type != "expression_statement":
            continue
        call = stmt.named_child(0)
        if (
            call.type == "call_expression"
            and text(field(call, "function")) == "mux.Handle"
        ):
            args = children(field(call, "arguments"))
            if (
                len(args) == 2
                and args[0].type == "interpreted_string_literal"
                and _route_binding(args[1])
                and _rails_style(stmt, args[0])
            ):
                handles.add(call.start_byte)
    return handles
