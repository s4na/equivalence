"""Check JSON field lineage across Jbuilder scopes without loading Rails."""

import tempfile
import unittest
from pathlib import Path

from equivalence.rails_trace import Trace
from equivalence.rails_views import render_view


class ViewTests(unittest.TestCase):
    def render(self, templates, *variables):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, body in templates.items():
                view = root / f"app/views/{name}.json.jbuilder"
                view.parent.mkdir(parents=True, exist_ok=True)
                view.write_text(body)
            self.ctx = Trace(root)
            env = {name: self.ctx.emit("input", name, None) for name in variables}
            render_view(self.ctx, "atlas/show", env)
            self.fields = {
                self.ctx.nodes[i]["label"]: self.ctx.nodes[i] for i in self.ctx.outputs
            }
            return {k: self.ctx.inputs([v["id"]]) for k, v in self.fields.items()}

    def test_partial_bindings_and_guards_are_distinct_from_data(self):
        values = self.render(
            {
                "atlas/show": """
                    json.cache! @revision do
                      json.partial! 'tile', tile: @current
                      json.nearby @other, partial: "atlas/tile", as: :tile if @visible
                    end
                """,
                "atlas/_tile": """
                    json.(tile, :scale, :dpi)
                    json.center do
                      json.extract! tile, :north
                      json.set! 'x~/y', @origin
                    end
                """,
            },
            "@revision",
            "@current",
            "@other",
            "@visible",
            "@origin",
        )
        self.assertEqual(
            values,
            {
                "/scale": ["@current"],
                "/dpi": ["@current"],
                "/center/north": ["@current"],
                "/center/x~0~1y": ["@origin"],
                "/nearby/scale": ["@other"],
                "/nearby/dpi": ["@other"],
                "/nearby/center/north": ["@other"],
                "/nearby/center/x~0~1y": ["@origin"],
            },
        )
        self.assertEqual(
            self.ctx.inputs(self.fields["/nearby/scale"]["guards"]), ["@visible"]
        )
        self.assertNotIn("guards", self.fields["/scale"])
        self.assertEqual(
            self.fields["/scale"]["file"], "app/views/atlas/_tile.json.jbuilder"
        )

    def test_collections_pass_their_own_record_to_the_block_or_partial(self):
        values = self.render(
            {
                "atlas/show": """
                    json.sections @regions do |region|
                      json.slug region.slug
                      json.layers do
                        json.array! @layers, partial: "atlas/layer", as: :layer, cached: true
                      end
                    end
                    json.hues do
                      json.array!(@colors) { |color| json.code color }
                    end
                """,
                "atlas/_layer": "json.opacity layer.opacity",
            },
            "@regions",
            "@layers",
            "@colors",
        )
        self.assertEqual(
            values,
            {
                "/sections/*/slug": ["@regions"],
                "/sections/*/layers/*/opacity": ["@layers"],
                "/hues/*/code": ["@colors"],
            },
        )

    def test_array_directive_consumes_exactly_one_collection_level(self):
        values = self.render(
            {
                "atlas/show": """
                    @tiles = @cells.map { |cell| { size: cell.size, unit: @unit } }
                    json.flat do
                      json.array! @tiles
                    end
                    json.matrix do
                      json.array! @rows.map { |row| @tiles }
                    end
                    json.block do
                      json.array!(@tiles) { |tile| json.body tile }
                    end
                    json.partial do
                      json.array! @tiles, partial: "atlas/piece", as: :piece
                    end
                    json.raw do
                      json.array! @cells
                    end
                    json.labels do
                      json.array! @cells, :label
                    end
                """,
                "atlas/_piece": "json.body piece",
            },
            "@cells",
            "@unit",
            "@rows",
        )
        self.assertEqual(
            values,
            {
                "/flat/*/size": ["@cells"],
                "/flat/*/unit": ["@unit"],
                "/matrix/*/*/size": ["@cells"],
                "/matrix/*/*/unit": ["@unit"],
                "/block/*/body/size": ["@cells"],
                "/block/*/body/unit": ["@unit"],
                "/partial/*/body/size": ["@cells"],
                "/partial/*/body/unit": ["@unit"],
                "/raw/*": ["@cells"],
                "/labels/*/label": ["@cells"],
            },
        )
        self.assertEqual(self.ctx.gaps, [])

    def test_array_directive_keeps_each_literal_element_and_nested_dimension(self):
        values = self.render(
            {
                "atlas/show": """
                    @frames = [{ zoom: @zoom }, { axes: [{ unit: @unit }] }]
                    json.array! @frames
                """,
            },
            "@zoom",
            "@unit",
        )
        self.assertEqual(values, {"/*/zoom": ["@zoom"], "/*/axes/*/unit": ["@unit"]})
        self.assertEqual(self.ctx.gaps, [])

    def test_partial_locals_and_arrays_are_isolated_from_the_caller(self):
        values = self.render(
            {
                "atlas/show": """
                    base = @grid
                    json.partial! partial: "atlas/region", collection: @regions,
                      as: :region, locals: { base: }
                    json.overview base
                """,
                "atlas/_region": """
                    json.extent base
                    base = region
                    json.origin base
                """,
            },
            "@grid",
            "@regions",
        )
        self.assertEqual(
            values,
            {
                "/*/extent": ["@grid"],
                "/*/origin": ["@regions"],
                "/overview": ["@grid"],
            },
        )

    def test_dynamic_and_recursive_partials_leave_gaps_but_keep_known_fields(self):
        values = self.render(
            {
                "atlas/show": """
                    json.partial! @name
                    json.partial! '../other'
                    json.partial! 'recursive'
                    json.known @value
                """,
                "atlas/_recursive": "json.partial! 'recursive'",
                "_other": "json.unreachable @value",
            },
            "@value",
        )
        self.assertEqual(values, {"/known": ["@value"]})
        self.assertEqual(len(self.ctx.gaps), 3)
