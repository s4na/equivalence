"""Full-text filters select records separately from exact lookups."""

import tempfile
import unittest
from pathlib import Path

from equivalence import trace_rails
from equivalence.rails_report import source_html


class SearchTrace(unittest.TestCase):
    def trace(self, action):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for path, source in {
            "config/routes.rb": "Rails.application.routes.draw { resources :tunes }",
            "app/models/tune.rb": "class Tune < ApplicationRecord; end",
            "app/controllers/tunes_controller.rb": f"""
                class TunesController < ApplicationController
                  def index
                    {action}
                    render json: rows.map {{ |t| {{ pitch: t.pitch }} }}
                  end

                  def ranked(tokens, allowed)
                    idx = ActiveSearch.index(:scores)
                    idx.search(tokens.strip).filter(allowed)
                  end
                end
            """,
        }.items():
            file = root / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(source)
        return trace_rails(root, "GET /tunes")

    def test_argument_and_guard_dependencies_survive_conversion(self):
        result = self.trace("""
            mode = params[:enabled] ? params[:scale] : nil
            hits = ranked(params[:melody], { key: mode, tempo: params[:speed] })
            native = hits.limit(params[:maximum]).to_native_query
            rows = Tune.joins(native.model.table_name).merge(native.except(:select))
        """)
        self.assertEqual(result["gaps"], [])
        search, filters, limit, native, join, merge = result["queries"]
        self.assertEqual(join["inputs"], [])
        self.assertEqual(search["index"], "scores")
        self.assertEqual(search["operation"], "search")
        self.assertEqual(search["inputs"], ["melody"])
        self.assertEqual(filters["operation"], "filter")
        self.assertEqual(filters["receiver_inputs"], ["melody"])
        self.assertEqual(filters["arguments"]["key"]["inputs"], ["scale"])
        self.assertEqual(filters["arguments"]["key"]["guard_inputs"], ["enabled"])
        self.assertEqual(filters["arguments"]["tempo"]["inputs"], ["speed"])
        self.assertNotIn("guard_inputs", filters["arguments"]["tempo"])
        self.assertEqual(limit["inputs"], ["maximum"])
        self.assertEqual(native["operation"], "to_native_query")
        output = result["outputs"][0]
        self.assertIn("enabled", output["guard_inputs"])
        self.assertNotIn("enabled", output["inputs"])
        self.assertEqual(set(output["paths"]), {"scale", "speed", "maximum", "melody"})
        self.assertIn(filters["node"], output["paths"]["scale"])
        self.assertIn(search["node"], output["paths"]["melody"])
        self.assertNotIn(search["node"], output["paths"]["speed"])
        self.assertIn(merge["node"], output["paths"]["melody"])

    def test_exact_lookup_does_not_hide_the_search_path(self):
        result = self.trace("""
            phrase = params[:part]
            rows = Tune.where(code: phrase)
            unless rows.exists?
              scanned = ActiveSearch.index("phrases").search(phrase)
              dist = params[:rounded] ? params[:interval] : nil
              rows = scanned.filter(octave: params[:register], distance: dist).to_native_query
            end
        """)
        output = result["outputs"][0]
        where, _, search, filters, native = result["queries"]
        self.assertIn(where["node"], output["paths"]["part"])
        self.assertIn("search_paths", output)
        self.assertIn(search["node"], output["search_paths"]["part"])
        self.assertIn(native["node"], output["search_paths"]["part"])
        self.assertIn(filters["node"], output["paths"]["register"])
        self.assertNotIn("guard_inputs", filters["arguments"]["octave"])
        self.assertEqual(filters["arguments"]["distance"]["guard_inputs"], ["rounded"])
        html = source_html({"scope": "", "endpoints": [result]})
        self.assertIn("part → search → filter → to_native_query", html)
        self.assertIn("index = phrases", html)
        self.assertIn("guards rounded", html)

    def test_conditional_active_record_arguments_are_separate(self):
        result = self.trace("""
            value = params[:wide] ? params[:high] : params[:low]
            rows = Tune.where(note: value, kind: params[:style])
        """)
        args = result["queries"][0]["arguments"]
        self.assertEqual(args["note"]["guard_inputs"], ["wide"])
        self.assertEqual(args["note"]["inputs"], ["high", "low"])
        self.assertNotIn("guard_inputs", args["kind"])

    def test_unrelated_search_methods_are_not_database_calls(self):
        result = self.trace("""
            rows = Shelf.index(:scores).search(params[:phrase]).filter(bpm: 120)
        """)
        self.assertFalse(result["queries"])
        self.assertEqual(result["result"], "unknown")

    def test_dynamic_index_is_not_assumed_literal(self):
        result = self.trace("""
            rows = ActiveSearch.index(params[:library]).search(params[:text])
        """)
        self.assertEqual(result["result"], "unknown")
        self.assertTrue(
            any("dynamic search index" in g["reason"] for g in result["gaps"])
        )
