"""Dispatch real controller callbacks and inspect only the operations that ran."""

import hashlib
import shutil
import tempfile
import unittest
from pathlib import Path

from equivalence.execute import rails_run

RAILS = Path(__file__).resolve().parents[1] / "apps" / "rails"
CONTROLLER = """
class QuotesController < ActionController::API
  before_action :deny, if: :blocked?
  around_action :wrap
  after_action :finish, unless: :empty?
  rescue_from ArgumentError, with: :invalid

  def show
    case params[:units]
    when 'error' then params[:amount].to_i(1)
    when 'typed'
      params[:yes] = true
      params[:no] = false
      params[:yes]
      params[:no]
      params[:items]
      head :ok
    else render json: { amount: params[:amount].to_i }
    end
  end

  private

  def wrap
    yield
  end

  def finish; end

  def empty?
    !request.query_parameters.key?('amount')
  end

  def blocked?
    params[:units] == 'blocked'
  end

  def deny
    head :forbidden
  end

  def invalid
    head :unprocessable_content
  end
end
"""


def stamp(value):
    return "nil" if value is None else "s:" + hashlib.sha256(value.encode()).hexdigest()


class RubyInputs(unittest.TestCase):
    def test_request_observations(self):
        cases = [
            ("", None, 0),
            ("?amount=", "", 0),
            ("?amount=7&amount=3", "3", 3),
            ("?amount=3&amount=7", "7", 7),
            ("?amount=12units", "12units", 12),
        ]
        paths = ["/quotes/pass" + query for query, _, _ in cases]
        paths.extend(
            [
                "/quotes/blocked?amount=7",
                "/quotes/error?amount=5",
                "/quotes/typed?items[]=x",
            ]
        )
        with tempfile.TemporaryDirectory() as folder:
            root = shutil.copytree(RAILS, Path(folder) / "rails")
            (root / "app/controllers/quotes_controller.rb").write_text(CONTROLLER)
            records = rails_run(root, paths)

        self.assertFalse(any(r["partial"] for r in records))

        def phases(record):
            self.assertTrue(record["callbacks"]["complete"])
            return [
                (event["kind"], event.get("method"))
                for event in record["callbacks"]["events"]
                if event["chain"] == "process_action"
                and (
                    event.get("method") in ("deny", "wrap", "finish")
                    or event["kind"] == "halt"
                )
            ]

        self.assertEqual(phases(records[0]), [("around", "wrap")])
        self.assertEqual(phases(records[1]), [("around", "wrap"), ("after", "finish")])
        self.assertEqual(phases(records[-3]), [("before", "deny"), ("halt", None)])
        for record, (_, raw, result) in zip(records[:-3], cases, strict=True):
            self.assertEqual(record["status"], 200)
            self.assertEqual(
                [e["text"] for e in record["events"] if e["phase"] == "enter"],
                [
                    "blocked?",
                    "wrap",
                    "show",
                    "empty?",
                    *([] if raw is None else ["finish"]),
                ],
            )
            self.assertEqual(
                record["observations"][-2:],
                [
                    {"op": "read", "key": "amount", "value": stamp(raw)},
                    {
                        "op": "to_i",
                        "input": stamp(raw),
                        "value": f"n:{result}",
                        "error": None,
                    },
                ],
            )

        blocked, error, typed = records[-3:]
        self.assertEqual(blocked["status"], 403)
        self.assertEqual(
            [e["text"] for e in blocked["events"] if e["phase"] == "enter"],
            ["blocked?", "deny"],
        )
        self.assertEqual(
            blocked["observations"],
            [{"op": "read", "key": "units", "value": stamp("blocked")}],
        )

        self.assertEqual(error["status"], 422)
        self.assertEqual(
            [e["text"] for e in error["events"] if e["phase"] in ("enter", "raise")],
            ["blocked?", "wrap", "show", "ArgumentError", "invalid"],
        )
        self.assertEqual(
            error["observations"][-1],
            {"op": "to_i", "input": stamp("5"), "value": None, "error": "raised"},
        )
        self.assertEqual(
            typed["observations"][-3:],
            [
                {"op": "read", "key": "yes", "value": "b:true"},
                {"op": "read", "key": "no", "value": "b:false"},
                {"op": "read", "key": "items", "value": None},
            ],
        )
        for event in typed["events"]:
            if event["phase"] == "input" and event["text"] in ("yes", "no"):
                self.assertEqual(event["vars"]["value"], "")
