"""Share traversal and literal rules without booting either application."""

import unittest

import tree_sitter_go
import tree_sitter_ruby
from tree_sitter import Language, Parser

from equivalence.model import Unsupported
from equivalence.route_keys import parse_endpoint, route_key
from equivalence.syntax import children, field, literal, text, walk


class SourceSyntax(unittest.TestCase):
    def test_walk_skips_comments_and_keeps_source_order(self):
        for grammar, source in (
            (tree_sitter_ruby, b'pick("left", # ignore\n "right")'),
            (
                tree_sitter_go,
                b'package sample\nfunc init() { pick("left", /* ignore */ "right") }',
            ),
        ):
            top = Parser(Language(grammar.language())).parse(source).root_node
            self.assertFalse(top.has_error)
            nodes = list(walk(top))
            self.assertNotIn("comment", [node.type for node in nodes])
            call = next(n for n in nodes if n.type in ("call", "call_expression"))
            args = children(field(call, "arguments"))
            self.assertEqual([literal(a) for a in args], ["left", "right"])
            self.assertEqual(
                [text(n) for n in nodes if n in args], ['"left"', '"right"']
            )

    def test_interpolated_string_cannot_become_a_literal(self):
        top = (
            Parser(Language(tree_sitter_ruby.language()))
            .parse(b'"find/#{key}"')
            .root_node
        )
        with self.assertRaisesRegex(Unsupported, "dynamic string"):
            literal(children(top)[0])

    def test_endpoint_key_uses_positions_and_rejects_repeated_names(self):
        key = parse_endpoint("/items/:slug/tags/:id")
        self.assertEqual(
            route_key("GET", "/items/{name}/tags/{tag}", "go"),
            (key, {"name": "path2", "tag": "path4"}),
        )
        with self.assertRaisesRegex(Unsupported, "duplicate path parameter"):
            parse_endpoint("get /items/:id/tags/:id")
