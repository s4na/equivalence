"""Resolve callback registrations without tracing model or controller methods."""

import tempfile
import unittest
from pathlib import Path

from equivalence.rails_action_callbacks import ActionCallbacks
from equivalence.rails_graph import Evidence
from equivalence.rails_members import Members
from equivalence.syntax import children, field, text


class Registrations(unittest.TestCase):
    def resolve(self, declarations, action="index"):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = root / "app/controllers/items_controller.rb"
        path.parent.mkdir(parents=True)
        path.write_text(declarations)
        ctx = Evidence(root)
        plan = ActionCallbacks(ctx, action)
        for node in children(ctx.parse("app/controllers/items_controller.rb")):
            plan.register(node, text(field(node, "method")), {})
        return plan.resolve(), ctx.gaps

    def compile(self, declarations, action="index"):
        callbacks, gaps = self.resolve(declarations, action)
        return Members(action_callbacks=callbacks).callbacks, gaps

    def test_invert_a_single_skip_predicate(self):
        for kind, opposite in (("if", "unless"), ("unless", "if")):
            with self.subTest(kind=kind):
                items, gaps = self.resolve(f"""
                    before_action :load
                    skip_before_action :load, {kind}: :skip?
                    after_action :audit, {kind}: :required?
                """)
                self.assertTrue(gaps)
                self.assertEqual(
                    [(c.name, c.condition.kind, c.condition.name) for c in items],
                    [("load", opposite, "skip?"), ("audit", kind, "required?")],
                )

    def test_unresolved_conditions_do_not_become_unconditional(self):
        for declarations in (
            "before_action :load, if: -> { active? }",
            "before_action :load, if: :enabled?, unless: :disabled?",
            "before_action :load, if: :enabled?, only: actions",
            "before_action :load, if: :enabled?; skip_before_action :load, if: :skip?",
            "before_action :load; skip_before_action :load, unless: toggle",
        ):
            with self.subTest(declarations=declarations):
                callbacks, gaps = self.resolve(declarations)
                self.assertTrue(gaps)
                self.assertEqual(callbacks, [])

    def test_skips_and_replacements_do_not_leave_obsolete_gaps(self):
        names, gaps = self.compile("""
          before_action :load, if: :enabled?
          skip_before_action :load
          before_action :check, unless: :disabled?
          before_action :check
          skip_after_action :missing, raise: false
        """)
        self.assertEqual(names, ["check"])
        self.assertEqual(gaps, [])

    def test_skip_inverts_the_filters_independently(self):
        code = """
          before_action :check
          skip_before_action :check, only: :show, except: [:show, :new]
        """
        for action, names in (("show", []), ("new", ["check"]), ("index", [])):
            with self.subTest(action=action):
                self.assertEqual(self.compile(code, action), (names, []))

    def test_missing_callback_is_checked_before_action_filters(self):
        for phase in ("before", "after", "around"):
            skip = f"skip_{phase}_action :check"
            with self.subTest(phase=phase):
                for prefix in ("", f"{phase}_action :check; {skip}; "):
                    code = f"{prefix}{skip}, only: :show"
                    names, gaps = self.compile(code, "index")
                    self.assertEqual(names, [])
                    self.assertEqual(len(gaps), 1)
                    self.assertIn(
                        f"missing controller callback: skip_{phase}", gaps[0]["reason"]
                    )
                    self.assertEqual(self.compile(code + ", raise: false"), ([], []))

    def test_same_name_can_have_three_phases(self):
        code = """
          before_action :check, :last
          after_action :check
          around_action :check
          skip_around_action :check
          prepend_before_action :first
        """
        names, gaps = self.compile(code)
        self.assertEqual(names, ["first", "check", "last"])
        self.assertEqual(len(gaps), 1)
        self.assertIn("after_action", gaps[0]["reason"])

    def test_ambiguous_registrations_leave_gaps(self):
        for declaration in (
            "before_action :load, prepend: setting",
            "before_action :load, only: :new, only: :index",
            'before_action :load, "only" => :new',
            "other.before_action :load",
            "before_action :load do; extra; end",
            "before_action :load; skip_before_action :load; skip_before_action :load",
        ):
            with self.subTest(declaration=declaration):
                _, gaps = self.compile(declaration)
                self.assertTrue(gaps)
