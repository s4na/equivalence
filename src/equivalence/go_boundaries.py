"""Find possible boundary calls reached from a literal net/http registration."""

from pathlib import Path

import tree_sitter_go
from tree_sitter import Language, Parser

from .boundaries import Candidates, Operation, statement_operations
from .discovery import children, field, walk
from .inventory import _FILE_LIMIT, _go_files, _go_key, _string_expr
from .link import resolve
from .model import Unsupported, require
from .rails_views import pointer


def _sources(root):
    require(root.is_dir() and not root.is_symlink(), "expected a Go directory")
    sources = {}
    remaining = 32 * 1024 * 1024
    for path in sorted(_go_files(root)):
        with path.open("rb") as f:
            data = f.read(min(_FILE_LIMIT, remaining) + 1)
        remaining -= len(data)
        require(
            remaining >= 0 and len(data) <= _FILE_LIMIT and len(sources) < 4096,
            "Go snapshot too large",
        )
        sources[path.relative_to(root).as_posix()] = data.decode("utf8")
    return sources


def _lookup(links, node):
    if node is None:
        return None
    name = field(node, "field") or node
    return links.get(str(name.start_byte))


def _fields(node, prefix="", depth=0):
    require(depth < 32, "nested Go response")
    if node.type == "literal_element" and len(children(node)) == 1:
        node = children(node)[0]
    if node.type != "composite_literal":
        require(prefix, "unresolved Go response")
        yield prefix
        return
    require(field(node, "type").type == "map_type", "unsupported Go response type")
    for item in children(field(node, "body")):
        key = children(field(item, "key"))
        require(len(key) == 1 and field(item, "value"), "unsupported Go response key")
        name = _string_expr(key[0], {})
        yield from _fields(field(item, "value"), pointer(prefix, name), depth + 1)


def _reachable(node):
    # A closure passed to another API need not execute during the request.
    pending = [field(node, "body")]
    while pending:
        entry = pending.pop()
        if entry is None or entry.type == "func_literal":
            continue
        if entry.type == "call_expression":
            yield entry
        pending.extend(reversed(children(entry)))


def _registration_key(raw):
    # A trailing slash is a subtree match, including the common "/" fallback.
    methodless = raw.startswith("/")
    route = "GET " + raw if methodless else raw
    key = _go_key(route + "{_tail...}" if route.endswith("/") else route)
    return "* " + key.split(" ")[1] if methodless else key


def _accepts(method, verb):
    return method in ("*", verb) or (method == "GET" and verb == "HEAD")


def _can_shadow(pattern, other):
    # A broader ServeMux fallback cannot override a literal route. If the
    # paths specialize different slots, leave dispatch to the concrete check.
    verb, path = pattern.split(" ")
    method, alternative = other.split(" ")
    if not _accepts(method, verb):
        return False
    selected, candidate = path.split("/"), alternative.split("/")
    narrower = False
    for a, b in zip(selected, candidate):
        if "*" in (a, b):
            return narrower or (a == "*" and b != "*")
        if a != b and ":" not in (a, b):
            return False
        if a == ":" and b != ":":
            narrower = True
    return narrower and len(selected) == len(candidate)


def ambiguous(request, overlaps) -> bool:
    """Could a different Go registration take this concrete request?"""
    actual = request["path"].partition("?")[0].split("/")
    for raw in overlaps:
        method, path = _registration_key(raw).split(" ")
        if not _accepts(method, request["method"]):
            continue
        parts = path.split("/")
        if parts[-1] == "*" and len(actual) >= len(parts):
            parts = parts[:-1]
        elif len(actual) != len(parts):
            continue
        if all(a == b or (a == ":" and b) for a, b in zip(parts, actual)):
            return True
    return False


def _handler(file, node, refs, targets):
    # Handle accepts a HandlerFunc conversion as well as named handlers.
    if _lookup(refs, field(node, "function")) == "net/http.HandlerFunc":
        node = children(field(node, "arguments"))[0]
    if node.type == "func_literal":
        return file, node
    if node.type in ("identifier", "selector_expression"):
        return targets.get(_lookup(refs, node))
    if node.type != "call_expression":
        return None
    factory = targets.get(_lookup(refs, field(node, "function")))
    if factory is None:
        return None
    # Only the returned closure runs on dispatch. Setup code and conditional
    # factories must not be counted as request-time operations.
    file, declaration = factory
    blocks = children(field(declaration, "body"))
    statements = children(blocks[0]) if blocks else []
    if len(statements) == 1 and statements[0].type == "return_statement":
        expressions = children(statements[0])
        values = children(expressions[0]) if expressions else []
        if len(values) == 1 and values[0].type == "func_literal":
            return file, values[0]
    return None


def _handler_writer(file, node):
    params = children(field(node, "parameters"))
    writer = field(params[0], "name") if params else None
    if writer is not None:
        return f"net/http.ResponseWriter:{file}:{writer.start_byte}"
    return None


def _response_encoder(refs, call, expected):
    encoder = field(field(call, "function"), "operand")
    if _lookup(refs, field(encoder, "function")) == "encoding/json.NewEncoder":
        writer = children(field(encoder, "arguments"))[0]
        if writer.type in ("identifier", "selector_expression"):
            target = _lookup(refs, writer)
            if target == "io.Discard":
                return False
            if expected and target == expected:
                return True
    raise Unsupported("unverified Go JSON writer")


def go_candidates(root, pattern):
    sources = _sources(Path(root))
    module, links = resolve(Path(root), sources, sites=True)
    result = Candidates()
    if not module:
        result.gaps.append("Go module required to resolve call sites")
        return result
    parser = Parser(Language(tree_sitter_go.language()))
    targets, registrations = {}, []
    for file, source in sources.items():
        if file not in links:
            result.gaps.append("unresolved Go package for " + file)
            continue
        top = parser.parse(source.encode()).root_node
        require(not top.has_error, "Go source syntax error")
        refs = links[file]
        for node in walk(top):
            if node.type in ("function_declaration", "method_declaration"):
                targets[f"{file}:{field(node, 'name').start_byte}"] = (file, node)
            if node.type != "call_expression":
                continue
            if _lookup(refs, field(node, "function")) not in (
                "net/http.HandleFunc",
                "net/http.Handle",
            ):
                continue
            args = children(field(node, "arguments"))
            if len(args) != 2:
                continue
            try:
                raw = _string_expr(args[0], {})
                key = _registration_key(raw)
            except Unsupported:
                result.gaps.append("unresolved registration in " + file)
                continue
            if key == pattern:
                if registrations:
                    result.overlaps.append(raw)
                registrations.append((file, args[1], refs))
            elif _can_shadow(pattern, key):
                result.overlaps.append(raw)
    if len(registrations) != 1:
        result.gaps.append("missing or ambiguous Go registration")
        return result
    first = _handler(*registrations[0], targets)
    if first is None:
        result.gaps.append("unresolved Go handler")
        return result
    queue = [first]
    writer = _handler_writer(*first)
    visited = set()
    while queue:
        file, function = queue.pop()
        if function in visited:
            continue
        visited.add(function)
        require(len(visited) <= 1024, "Go call graph limit exceeded")
        for call in _reachable(function):
            target = _lookup(links.get(file, {}), field(call, "function"))
            if target in targets:
                queue.append(targets[target])
                continue
            if not target:
                continue
            site = f"{file}:{call.start_point.row + 1}"
            args = children(field(call, "arguments"))
            try:
                if target == "encoding/json.Encode" and len(args) == 1:
                    if not _response_encoder(links[file], call, writer):
                        continue
                    for name in _fields(args[0]):
                        result.add(Operation("http", "field", name), site)
                elif target.startswith("database/sql."):
                    name = target.split(".")[-1]
                    if name.removesuffix("Context") not in (
                        "Query",
                        "QueryRow",
                        "Exec",
                    ):
                        if name.startswith("Prepare"):
                            result.gaps.append("prepared statement at " + site)
                        continue
                    pos = int(name.endswith("Context"))
                    require(pos < len(args), "missing Go SQL")
                    for op in statement_operations(_string_expr(args[pos], {})):
                        result.add(op, site)
            except Unsupported as exc:
                result.gaps.append(f"{exc} at {site}")
    return result
