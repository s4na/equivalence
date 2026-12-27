"""Feature labels describe framework syntax, independent of file discovery."""

import unittest

import tree_sitter_ruby
from tree_sitter import Language, Parser

from equivalence.rails_signals import signals
from equivalence.syntax import walk


def classify(code):
    tree = Parser(Language(tree_sitter_ruby.language())).parse(code.encode())
    return [signal for node in walk(tree.root_node) for signal in signals(node)]


class RailsSignals(unittest.TestCase):
    def test_association_options_emit_only_fixed_labels(self):
        self.assertEqual(
            classify(
                "belongs_to :account, counter_cache: :custom_count, optional: true"
            ),
            [("associations", "belongs_to"), ("callbacks", "counter_cache")],
        )
        self.assertIn(
            ("validations", "belongs_to presence"),
            classify("belongs_to :account"),
        )

    def test_dynamic_call_reports_the_selector_only(self):
        self.assertEqual(
            classify('service.public_send("private_action", value)'),
            [("dynamic", "public_send")],
        )

    def test_receiver_distinguishes_framework_helpers(self):
        self.assertIn(("i18n", "Time.zone"), classify("Time.zone"))
        self.assertEqual(classify("object.zone"), [])
