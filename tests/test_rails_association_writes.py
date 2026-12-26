"""Check identity, membership and conditional writes across associated records."""

import tempfile
import unittest
from pathlib import Path

from equivalence import trace_rails


class AssociationWrites(unittest.TestCase):
    def trace(self, body, model, view=None):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        files = {
            "config/routes.rb": "Rails.application.routes.draw { resources :albums }",
            "app/controllers/albums_controller.rb": f"""
              class AlbumsController < ApplicationController
                def update
                  album = Album.find(params[:id])
                  {body}
                end
              end
            """,
            "app/models/album.rb": f"class Album < ApplicationRecord\n{model}\nend",
            "app/models/label.rb": "class Label < ApplicationRecord; end",
            "app/models/track.rb": "class Track < ApplicationRecord; end",
            "app/models/slot.rb": "class Slot < ApplicationRecord; belongs_to :track; end",
        }
        if view:
            files["app/views/albums/update.json.jbuilder"] = view
        for path, source in files.items():
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(source)
        result = trace_rails(root, "PATCH /albums/1")
        return result, {item["field"]: item for item in result["outputs"]}

    def test_record_assignment_changes_the_related_lookup_and_foreign_key(self):
        report, fields = self.trace(
            """
              label = Label.find(params[:choice])
              album.assign_label(label, params[:note])
              render json: { code: album.imprint.id, stored: album.publisher_id,
                             original: album.id, note: album.note }
            """,
            """
              belongs_to :imprint, class_name: "Label", foreign_key: :publisher_id
              def assign_label(destination, text)
                transaction { update!(imprint: destination, note: text) }
              end
            """,
        )
        _, selection, write = report["queries"]
        for key in ("/code", "/stored"):
            self.assertEqual(set(fields[key]["inputs"]), {"choice", "id"})
            path = fields[key]["paths"]["choice"]
            self.assertLess(path.index(selection["node"]), path.index(write["node"]))
        self.assertEqual(fields["/original"]["inputs"], ["id"])
        self.assertEqual(fields["/note"]["inputs"], ["id", "note"])

    def test_assignment_uses_only_the_declared_key_of_a_created_record(self):
        _, fields = self.trace(
            """
              label = Label.create!(code: params[:code], theme: params[:theme])
              album.update!(label: label)
              render json: { stored: album.label_id, chosen: album.label.code,
                             theme: album.label.theme }
            """,
            "belongs_to :label, primary_key: :code",
        )
        for name in ("/stored", "/chosen"):
            self.assertEqual(fields[name]["inputs"], ["code", "id"])
        self.assertIn("theme", fields["/theme"]["paths"])

    def test_assigned_new_record_retains_individual_attributes_after_save(self):
        for statement in (
            "album = Album.create!(label: draft)",
            "album = Album.new(label: draft); album.save!",
        ):
            with self.subTest(statement=statement):
                report, fields = self.trace(
                    f"""
                      draft = Label.new(name: params[:artist], theme: params[:style])
                      {statement}
                      render json: {{ name: album.label.name, fk: album.label_id }}
                    """,
                    "belongs_to :label",
                )
                self.assertEqual(fields["/name"]["inputs"], ["artist"])
                self.assertEqual(fields["/fk"]["inputs"], [])
                self.assertEqual(report["result"], "unknown")
                self.assertTrue(any("autosave" in g["reason"] for g in report["gaps"]))

    def test_latest_association_key_wins_even_after_record_assignment(self):
        _, fields = self.trace(
            """
              album.update!(label: Label.find(params[:first]))
              album.update!(label_id: params[:last])
              render json: { key: album.label.id }
            """,
            "belongs_to :label",
        )
        self.assertEqual(fields["/key"]["inputs"], ["id", "last"])

    def test_collection_extension_writes_reach_only_the_same_owners_join(self):
        report, fields = self.trace(
            """
              other = Album.find(params[:second])
              saved = album.tracks
              earlier = saved.ids
              queue = album.slots
              queue.sync(add: Track.where(id: params[:add]), drop: params[:remove]) if params[:apply]
              render json: { list: album.tracks.ids, saved: saved.ids,
                             old: earlier, untouched: other.tracks.ids,
                             title: album.title }
            """,
            """
              has_many :slots do
                def sync(add:, drop:)
                  append_all(add)
                  destroy_by(track_id: drop) unless proxy_association.owner.frozen?
                end
                def append_all(recs)
                  scope = proxy_association.owner
                  key = scope.id
                  Slot.insert_all(recs.map { |r| { album_id: key, track_id: r.id } })
                end
              end
              has_many :tracks, through: :slots
            """,
        )
        writes = [q for q in report["queries"] if q["kind"] == "write"]
        self.assertEqual([q["operation"] for q in writes], ["insert_all", "destroy_by"])
        self.assertEqual(report["result"], "unknown")
        current = fields["/list/*"]
        self.assertEqual(set(current["inputs"]), {"id", "add", "remove"})
        for param, write in zip(("add", "remove"), writes, strict=True):
            self.assertEqual(write["model"], "Slot")
            self.assertIn(write["node"], current["paths"][param])
        self.assertIn("apply", current["guard_inputs"])
        self.assertEqual(fields["/saved/*"]["inputs"], current["inputs"])
        self.assertEqual(fields["/old/*"]["inputs"], ["id"])
        self.assertEqual(fields["/untouched/*"]["inputs"], ["second"])
        self.assertEqual(fields["/title"]["inputs"], ["id"])

    def test_iteration_refreshes_retained_collections_but_not_snapshots(self):
        report, fields = self.trace(
            """
              slots = album.slots
              before = album.slots.all.map { |slot| slot.track_id }
              selected = album.slots.all.select { |slot| slot.active? }
              other = Album.find(params[:second]).slots
              slots.insert_all([{ track_id: params[:added] }])
              render json: { ids: slots.map { |slot| slot.track_id }, old: before,
                             selected: selected.map { |slot| slot.track_id },
                             other: other.map { |slot| slot.track_id } }
            """,
            "has_many :slots",
        )
        write = report["queries"][-1]
        self.assertEqual(fields["/ids/*"]["inputs"], ["added", "id"])
        self.assertIn(write["node"], fields["/ids/*"]["paths"]["added"])
        self.assertEqual(fields["/old/*"]["inputs"], ["id"])
        self.assertEqual(fields["/selected/*"]["inputs"], ["id"])
        self.assertEqual(fields["/other/*"]["inputs"], ["second"])

    def test_template_iteration_refreshes_retained_rows_and_their_guards(self):
        _, fields = self.trace(
            """
              @tracks = album.tracks
              album.slots.destroy_by(track_id: params[:dropped])
            """,
            "has_many :slots\nhas_many :tracks, through: :slots",
            """
              json.array! @tracks do |track|
                json.code track.id
                json.visible true
              end
            """,
        )
        self.assertIn("dropped", fields["/*/code"]["paths"])
        self.assertIn("dropped", fields["/*/visible"]["guard_inputs"])
        self.assertEqual(fields["/*/visible"]["inputs"], [])

    def test_collection_size_reflects_guarded_writes_only_after_the_change(self):
        report, fields = self.trace(
            """
              slots = album.slots
              previous = slots.size
              slots.insert_all([{ track_id: params[:new] }]) if params[:apply]
              render json: { size: slots.size, length: slots.length, empty: slots.empty?,
                             previous: previous, standalone: album.size }
            """,
            "has_many :slots",
        )
        write = report["queries"][-1]
        self.assertEqual(write["operation"], "insert_all")
        for field in ("/size", "/length", "/empty"):
            self.assertIn("new", fields[field]["paths"])
            self.assertIn(write["node"], fields[field]["paths"]["new"])
            self.assertIn("apply", fields[field]["guard_inputs"])
        self.assertEqual(fields["/previous"]["inputs"], ["id"])
        self.assertEqual(fields["/standalone"]["inputs"], ["id"])

    def test_successive_collection_changes_both_contribute_to_reread(self):
        report, fields = self.trace(
            """
              slots = album.slots
              slots.insert_all([{ track_id: params[:addition] }])
              slots.where(track_id: params[:retired]).delete_all
              render json: { tracks: album.tracks.ids }
            """,
            """
              has_many :slots
              has_many :tracks, through: :slots
            """,
        )
        result = fields["/tracks/*"]
        self.assertEqual(set(result["inputs"]), {"id", "addition", "retired"})
        for query in report["queries"]:
            if query["kind"] == "write":
                self.assertIn(query["node"], result["queries"])

    def test_same_model_bulk_insert_without_owner_key_does_not_mutate_join(self):
        report, fields = self.trace(
            """
              album.slots.copy(params[:elsewhere])
              render json: { list: album.tracks.ids }
            """,
            """
              has_many :slots do
                def copy(destination)
                  Slot.insert_all([{ album_id: destination, note: proxy_association.owner.id }])
                end
              end
              has_many :tracks, through: :slots
            """,
        )
        self.assertIn("insert_all", [q["operation"] for q in report["queries"]])
        self.assertEqual(fields["/list/*"]["inputs"], ["id"])
