"""Reconcile independent source trees with saved synthetic request captures."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from equivalence.interventions import collect
from equivalence.recording import Sample
from equivalence.snapshots import evidence

TABLES = {
    "gauges": {
        key: {"level": level}
        for level, key in enumerate(("1", "2", "0", "3", "invalid", "%20"), 10)
    }
}
REQUEST = {"method": "GET", "path": "/gauges/1"}


def sample(request=REQUEST, tables=TABLES, *, extra=False):
    key = request["path"].split("/")[-1]
    if key == "new":
        value, sql = 0, []
    else:
        value = tables["gauges"][key]["level"]
        sql = [{"sql": "SELECT level FROM gauges WHERE id = ?", "args": [key]}]
    if extra:
        sql.append({"sql": "SELECT count(*) FROM diagnostics", "args": []})
    raw = {"http": {"status": 200, "body": {"value": value}}, "sql": sql}
    return Sample(request, raw, tables, tables).record()


def bundle(domain):
    def capture(request, fixture):
        return fixture, sample(request, fixture["tables"])

    spec = {
        "request": {"method": "GET", "path": "/gauges/{slug}"},
        "path": {"slug": domain},
    }
    return collect(spec, {"tables": TABLES}, {}, capture)


class ReconcileCLI(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

        def write(name, source):
            file = self.root / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(source)

        write(
            "rails/config/routes.rb",
            """
            Rails.application.routes.draw do
              resources :gauges, only: [:new, :show]
            end
        """,
        )
        write("rails/app/models/gauge.rb", "class Gauge < ApplicationRecord; end")
        write(
            "rails/app/controllers/gauges_controller.rb",
            """
            class GaugesController < ApplicationController
              def show
                row = Gauge.find(params[:id])
                render json: {value: row.level}
              end

              def new
                render json: {value: 0}
              end
            end
        """,
        )
        write("go/go.mod", "module example.invalid/readings\n\ngo 1.22\n")
        write(
            "go/main.go",
            """
            package main
            import ("database/sql"; "encoding/json"; "net/http")

            type server struct { db *sql.DB }

            func main() {
                s := server{}
                http.HandleFunc("GET /gauges/{slug}", s.show)
            }

            func (s server) show(w http.ResponseWriter, r *http.Request) {
                level := s.level(r.PathValue("slug"))
                json.NewEncoder(w).Encode(map[string]int{"value": level})
            }

            func (s server) level(key string) int {
                var n int
                s.db.QueryRow("SELECT level FROM gauges WHERE id = ?", key).Scan(&n)
                return n
            }

            type other struct { db *sql.DB }

            func (s other) level(key string) int {
                var n int
                s.db.QueryRow("SELECT count(*) FROM diagnostics").Scan(&n)
                return n
            }
        """,
        )

    def reconcile(self, left, right, code, *options):
        for side, cases in (("left", left), ("right", right)):
            (self.root / side).write_text(json.dumps(cases))
        run = subprocess.run(
            [
                "equiv",
                "reconcile",
                "--rails",
                "rails",
                "--go",
                "go",
                "--endpoint",
                "GET /gauges/:id",
                "--left",
                "left",
                "--right",
                "right",
                "--json",
                "report",
                *options,
            ],
            cwd=self.root,
            check=False,
            capture_output=True,
            text=True,
            timeout=150,
        )
        self.assertEqual(run.returncode, code, run.stdout + run.stderr)
        self.assertTrue((self.root / "report").is_file(), run.stderr)
        report = json.loads((self.root / "report").read_text())
        self.assertEqual(json.loads(run.stdout), report["counts"])
        return report["observations"]

    def test_matching_calls_are_reachable_from_the_selected_handler(self):
        (row,) = self.reconcile({"read": sample()}, {"read": sample()}, 0)
        self.assertEqual(row["result"], "match")
        for side in ("rails", "go"):
            coverage = row[side]["coverage"]
            self.assertEqual(set(coverage), {"both"})
            self.assertEqual(
                {(op["action"], op["target"]) for op in coverage["both"]},
                {("field", "/value"), ("read", "gauges")},
            )

    def test_equal_observations_cannot_cover_missing_sources_or_probes(self):
        snapshot = {
            **evidence({"gauges": ["level"]}, TABLES, TABLES),
            "request": REQUEST,
            "http": sample()["http"],
        }
        cases = {"extra": sample(extra=True), "snapshot": snapshot}
        extra, partial = self.reconcile(cases, cases, 2)
        for row in (extra, partial):
            self.assertEqual(row["runtime"]["result"], "match")
            self.assertEqual(row["result"], "unknown")
        for side in ("rails", "go"):
            (unexpected,) = extra[side]["coverage"]["runtime_only"]
            self.assertEqual(unexpected["target"], "diagnostics")
            self.assertEqual(unexpected["calls"], [1])
            (missing,) = partial[side]["coverage"]["unmeasured"]
            self.assertEqual(missing["target"], "gauges")

    def test_http_difference_survives_a_source_gap(self):
        right = sample(extra=True)
        right["http"]["body"]["value"] += 1
        (row,) = self.reconcile({"read": sample(extra=True)}, {"read": right}, 1)
        self.assertEqual(row["result"], "different")
        self.assertIn("runtime_only", row["go"]["coverage"])
        self.assertEqual(row["runtime"]["layers"]["http"]["paths"], ["/body/value"])

    def test_trials_follow_path_position_despite_different_parameter_names(self):
        plan = bundle({"type": "integer", "min": 1, "max": 2})
        baseline, *trials = self.reconcile(plan, plan, 0, "--trials")
        self.assertEqual(baseline["case"], "0")
        self.assertEqual(baseline["result"], "match")
        self.assertFalse(baseline.get("measured_edges"))
        self.assertFalse(baseline.get("query_edges"))
        self.assertEqual(len(trials), len(plan["samples"]) - 1)
        for row in trials:
            self.assertEqual(row["result"], "match")
            self.assertEqual([r["result"] for r in row["trials"]], ["changed"] * 2)
            for trial in row["trials"]:
                self.assertEqual(trial["influence"]["mysql"], ["/statements/0"])
                self.assertEqual(trial["influence"]["http"], ["/body/value"])
            queries = row["query_edges"]
            self.assertCountEqual([q["phase"] for q in queries], ["baseline", "trial"])
            for query in queries:
                self.assertEqual(
                    (query["source"], query["target"], query["call"]),
                    ("path.slug", "gauges", 0),
                )
                self.assertTrue(query["candidates"])
            (edge,) = row["measured_edges"]
            self.assertEqual((edge["source"], edge["field"]), ("path.slug", "/value"))
            self.assertIn("via_query", edge["candidates"])

    def test_control_dispatched_to_new_cannot_explain_show(self):
        plan = bundle({"type": "enum", "values": ["new", "2"]})
        rows = self.reconcile(plan, plan, 2, "--trials")
        self.assertEqual(len(rows), len(plan["samples"]))
        for row in rows:
            self.assertEqual(row["result"], "unknown", row["case"])
            self.assertFalse(row.get("measured_edges"))
            self.assertFalse(row.get("query_edges"))
