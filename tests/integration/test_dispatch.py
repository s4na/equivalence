"""Reconcile actual Rails dispatch against unchanged sources after execution."""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from equivalence.follow import follow

APPS = Path(__file__).resolve().parents[1] / "apps"
CONTROLLER = """
class QuotesController < ActionController::API
  define_method(:first_price) { |n| Parcel.cost(n) }
  def second_price(n)
    Parcel.cost(n)
  end

  def show
    count = params[:units].to_i
    chosen = count == 2 ? :first_price : :second_price
    value = public_send(chosen, count)
    render json: { total: value }
  end

  def unused
    send(:second_price, 1)
  end
end
"""


class LiveDispatch(unittest.TestCase):
    def test_source_identity_and_multiple_targets(self):
        with tempfile.TemporaryDirectory() as folder:
            root = shutil.copytree(APPS / "rails", Path(folder) / "rails")
            controller = root / "app/controllers/quotes_controller.rb"
            controller.write_text(CONTROLLER)
            report, rails, _ = follow(
                root, APPS / "go", ["/quotes/:units"], values=["2", "4"]
            )
            self.assertEqual(report["http_counts"], {"match": 2})
            for row in report["endpoints"]:
                execution = row["execution"][0]
                self.assertTrue(execution["dispatch"]["complete"], execution)
                self.assertEqual(
                    execution["dispatch"],
                    rails["graphs"][row["endpoint"]]["dispatch"],
                )
            data = Path(folder) / "report.json"
            data.write_text(json.dumps(report))

            def reconcile(name):
                out = Path(folder) / name
                process = subprocess.run(
                    [
                        "equiv",
                        "rails-surface",
                        "--root",
                        root,
                        "--dispatch",
                        data,
                        "--json",
                        out,
                    ],
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(process.returncode, 2, process.stdout + process.stderr)
                return json.loads(out.read_text())

            result = reconcile("original.json")
            summary = result["dispatch"]
            self.assertEqual(summary["observed"], 2, summary)
            self.assertEqual(summary["unresolved"], 1, summary)
            self.assertEqual([g["signal"] for g in result["gaps"]], ["send"])
            self.assertEqual(
                {(row["signal"], row["target"]) for row in summary["targets"]},
                {
                    ("public_send", "first_price"),
                    ("public_send", "second_price"),
                    ("define_method", "first_price"),
                },
            )
            controller.write_text(CONTROLLER.replace("Parcel.cost(n)", "n"))
            stale = reconcile("edited.json")
            self.assertEqual(stale["dispatch"]["observed"], 0)
            self.assertEqual(stale["dispatch"]["unresolved"], 3)
            self.assertTrue(stale["dispatch"]["gaps"])
