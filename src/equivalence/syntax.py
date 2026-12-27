"""Read tree-sitter nodes shared by Ruby and Go source analyzers."""

from .model import require


def text(node):
    return node.text.decode("utf8") if node is not None else ""


def field(node, key):
    return node.child_by_field_name(key) if node is not None else None


def children(node):
    return (
        [n for n in node.named_children if n.type != "comment"]
        if node is not None
        else []
    )


def walk(node):
    pending = [node]
    while pending:
        item = pending.pop()
        yield item
        pending.extend(reversed(children(item)))


def literal(node):
    require(
        node is not None and node.type in ("string", "interpreted_string_literal"),
        "expected a literal string",
    )
    raw = text(node)
    require(
        raw[0] in ("'", '"')
        and "\\" not in raw
        and "#" + "{" not in raw
        and all(
            n.type in ("string_content", "interpreted_string_literal_content")
            for n in children(node)
        ),
        "dynamic string",
    )
    return raw[1:-1]


def only(items):
    require(len(items) == 1, "expected one expression")
    return items[0]


def statements(block):
    if block is None:
        return []
    seq = children(block)
    if len(seq) == 1 and seq[0].type == "statement_list":
        return children(seq[0])
    return seq


def function_body(fn):
    """Ruby endless methods store the expression itself in the body field."""
    body = field(fn, "body")
    if (
        fn.type in ("method", "singleton_method")
        and body is not None
        and body.type != "body_statement"
    ):
        return [body]
    return statements(body)
