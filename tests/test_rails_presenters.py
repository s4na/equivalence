"""Keep generated links and reflected reads independent of sibling writes."""

import tempfile
import unittest
from pathlib import Path

from equivalence import trace_rails


class RecordPresenters(unittest.TestCase):
    def trace(self, action, model="", helpers=""):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        files = {
            "config/routes.rb": "Rails.application.routes.draw { resources :exhibits }",
            "app/models/exhibit.rb": f"class Exhibit < ApplicationRecord\n{model}\nend",
            "app/controllers/exhibits_controller.rb": f"""
                class ExhibitsController < ApplicationController
                  def create
                    {action}
                  end
                  {helpers}
                end
            """,
        }
        for path, source in files.items():
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(source)
        report = trace_rails(root, "POST /exhibits")
        return report, {o["field"]: o for o in report["outputs"]}

    def test_generated_link_reads_identity_and_explicit_options(self):
        report, fields = self.trace("""
            item = Exhibit.create!(id: params[:code], location: params[:site])
            render json: { href: exhibit_path(item, locale: params[:lang]), canonical: url_for(item) }
        """)
        self.assertEqual(fields["/href"]["inputs"], ["code", "lang"])
        self.assertEqual(fields["/canonical"]["inputs"], ["code"])
        self.assertIn(report["queries"][0]["node"], fields["/href"]["paths"]["code"])

    def test_default_id_and_route_use_the_declared_primary_key(self):
        for declaration in (":code", '"code"'):
            with self.subTest(declaration=declaration):
                report, fields = self.trace(
                    """
                    item = Exhibit.create!(code: params[:key], title: params[:title])
                    render json: { href: exhibit_path(item), number: item.id }
                    """,
                    f"self.primary_key = {declaration}",
                )
                for name in ("/href", "/number"):
                    self.assertEqual(fields[name]["inputs"], ["key"])
                    self.assertIn(
                        report["queries"][0]["node"], fields[name]["paths"]["key"]
                    )

    def test_unresolved_primary_keys_leave_a_gap(self):
        for declaration in ("choose_key", "[:part, :code]", ":code if enabled?"):
            with self.subTest(declaration=declaration):
                report, _ = self.trace(
                    """
                    item = Exhibit.create!(code: params[:key])
                    render json: { href: exhibit_path(item) }
                    """,
                    f"self.primary_key = {declaration}",
                )
                self.assertEqual(report["result"], "unknown")
                self.assertTrue(
                    any("primary key" in gap["reason"] for gap in report["gaps"])
                )

    def test_to_param_macro_keeps_both_the_id_and_the_suffix(self):
        _, fields = self.trace(
            """
            item = Exhibit.create!(id: params[:num], slug: params[:key], location: params[:site])
            render json: { href: exhibit_path(item) }
            """,
            "to_param :slug",
        )
        self.assertEqual(fields["/href"]["inputs"], ["key", "num"])

    def test_custom_route_key_on_an_updated_record(self):
        report, fields = self.trace(
            """
            item = Exhibit.find(params[:id])
            item.update!(slug: params[:key], location: params[:site])
            render json: { href: exhibit_url(item) }
            """,
            "def to_param; slug.downcase; end",
        )
        self.assertEqual(fields["/href"]["inputs"], ["id", "key"])
        self.assertIn(report["queries"][-1]["node"], fields["/href"]["paths"]["key"])

    def test_nested_polymorphic_link_keeps_parent_and_child_keys(self):
        _, fields = self.trace(
            """
            parent = Exhibit.find(params[:parent])
            child = Exhibit.create!(slug: params[:key], location: params[:site])
            render json: { href: polymorphic_path([parent, child]) }
            """,
            "def to_param; slug; end",
        )
        self.assertEqual(fields["/href"]["inputs"], ["key", "parent"])

    def test_explicit_helper_is_not_treated_as_a_generated_link(self):
        _, fields = self.trace(
            """
            item = Exhibit.create!(location: params[:site])
            render json: { href: exhibit_url(item) }
            """,
            helpers="def exhibit_url(entry); entry.location; end",
        )
        self.assertEqual(fields["/href"]["inputs"], ["site"])

    def test_rich_text_reflection_tracks_one_input_on_create_and_update(self):
        model = """
            has_rich_text :caption

            def media_count
              slot = self.class.reflect_on_all_associations(:has_one).detect do |entry|
                ActionText::RichText == entry.klass
              end
              public_send(slot.name).embeds.size
            end
        """
        for start, inputs in (
            ("item = Exhibit.create!", ["text"]),
            ("item = Exhibit.find(params[:id]); item.update!", ["id", "text"]),
        ):
            with self.subTest(start=start):
                report, fields = self.trace(
                    f"""
                    {start}(caption: params[:text], location: params[:site])
                    render json: {{ media: item.media_count }}
                    """,
                    model,
                )
                self.assertEqual(fields["/media"]["inputs"], inputs)
                self.assertIn(
                    report["queries"][-1]["node"], fields["/media"]["paths"]["text"]
                )

    def test_reflection_checks_the_macro_and_rejects_multiple_candidates(self):
        action = """
            item = Exhibit.create!(custodian_id: params[:num], location: params[:site])
            ref = Exhibit.reflect_on_all_associations(:belongs_to).find { it.klass == Curator }
            render json: { associate: item.public_send(ref.name).id }
        """
        model = """
            belongs_to :custodian, class_name: "Curator"
            has_many :invited, class_name: "Curator"
        """
        _, fields = self.trace(action, model)
        self.assertEqual(fields["/associate"]["inputs"], ["num"])
        report, _ = self.trace(
            action, model + 'belongs_to :alternate, class_name: "Curator"'
        )
        self.assertEqual(report["result"], "unknown")
        self.assertTrue(any("ambiguous" in gap["reason"] for gap in report["gaps"]))

    def test_dynamic_reflection_predicate_remains_unknown(self):
        report, _ = self.trace(
            """
            item = Exhibit.create!(caption: params[:text], location: params[:site])
            render json: { media: item.media_count }
            """,
            """
            has_rich_text :caption
            def media_count
              slot = self.class.reflect_on_all_associations(:has_one).find { |entry| entry.klass == chosen }
              public_send(slot.name).embeds.size
            end
            """,
        )
        self.assertEqual(report["result"], "unknown")
