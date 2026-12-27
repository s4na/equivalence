"""Exercise method precedence and model declarations without file discovery."""

import unittest

import tree_sitter_ruby
from tree_sitter import Language, Parser

from equivalence.discovery import children, field
from equivalence.rails_macros import ModelMacros
from equivalence.rails_members import Members
from equivalence.rails_names import _definitions


def nodes(source):
    parser = Parser(Language(tree_sitter_ruby.language()))
    return children(parser.parse(source.encode()).root_node)


class MemberTests(unittest.TestCase):
    def test_local_method_replaces_inherited_visibility_and_remembers_super(self):
        base, child = nodes("def show; 1; end; def show; super; end")
        inherited = Members()
        inherited.define(base, True, False, {})
        own = Members()
        own.define(child, False, False, {})
        inherited.merge(own, "show", {})
        self.assertNotIn("show", inherited.private)
        self.assertEqual(inherited.methods["show"], child)
        self.assertEqual(inherited.overridden[child.id], base)

    def test_explicit_singleton_method_wins_over_extension(self):
        first, second = nodes("def open; 1; end; def open; 2; end")
        child = Members()
        direct = {}
        child.define(first, False, True, direct)
        child.define(second, False, "extension", direct)
        result = Members()
        result.merge(child, None, direct)
        self.assertEqual(result.class_methods["open"], ("method", first))

    def test_association_uses_supplied_namespace_resolver(self):
        members = Members()
        node = nodes("has_many :cards")[0]
        args = children(field(node, "arguments"))
        model = ModelMacros(None, lambda owner, name: owner + "::" + name)
        model.declare(members, {}, "has_many", args, {}, None, "Box")
        self.assertEqual(members.associations, {"cards": "Box::Card"})

    def test_only_declarations_contribute_names(self):
        source = "module Box; class Card; def read; Label = 1; end; end; end"
        root = nodes(source)[0].parent
        names = [name for name, _, _ in _definitions(root)]
        self.assertEqual(names, ["Box", "Box::Card"])
