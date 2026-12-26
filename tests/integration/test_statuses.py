"""Check literal HTTP status candidates without loading a Rails application."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

PARSER = Path(__file__).resolve().parents[2] / "src/equivalence/native/statuses.rb"


def scan(files):
    with tempfile.TemporaryDirectory() as root:
        output = subprocess.check_output(
            ["ruby", "--disable-gems", str(PARSER)],
            cwd=root,
            env={"PATH": os.environ.get("PATH", os.defpath)},
            input=json.dumps(files),
            text=True,
            timeout=20,
        )
    return dict(json.loads(line) for line in output.splitlines())


class ControllerStatuses(unittest.TestCase):
    def test_conditions_rescue_and_early_return(self):
        source = """module Api
  class ReceiptsController < ApplicationController
    def create
      return head(:forbidden) unless allowed?
      respond_to do |format|
        format.html { redirect_to target, status: :see_other }
        format.json { render json: payload, status: fresh? ? 201 : :ok }
      end
    rescue InvalidRecord
      self.head :bad_request
    end
  end
end"""
        (action,) = scan({"a.rb": source})["a.rb"]
        self.assertEqual((action["action"], action["line"]), ("create", 3))
        self.assertEqual(
            action["calls"],
            [
                {"method": "head", "line": 4, "status": "forbidden"},
                {"method": "redirect_to", "line": 6, "status": "see_other"},
                {"method": "render", "line": 7, "status": "201"},
                {"method": "render", "line": 7, "status": "ok"},
                {"method": "head", "line": 10, "status": "bad_request"},
            ],
        )

    def test_dynamic_arms_and_ambiguous_options_remain_unknown(self):
        source = """class ReceiptsController
  def show
    head ready? ? :ok : fallback
    render :row, status: (unless fresh? then :gone else 202 end)
    redirect_to target, status: result
    render json: payload, status: :created, **other
    head 600
    head(case code; when 1 then :accepted; else :not_found; end)
  end
end"""
        (action,) = scan({"b.rb": source})["b.rb"]
        self.assertEqual(
            [call["status"] for call in action["calls"]],
            ["ok", None, "gone", "202", None, None, None, "accepted", "not_found"],
        )

    def test_source_is_inert_and_status_must_belong_to_the_response(self):
        source = """raise 'must not run'
class ReceiptsController
  before_action { head :forbidden }
  def self.helper = head(:created)
  def index
    render json: { status: :gone }
    reporter.head :ok
    rows.create!(status: :accepted)
    callback = -> { head :not_found }
    redirect_to target
  end
end
class Summary
  def index = head(:conflict)
end"""
        self.assertEqual(
            scan({"broken.rb": "class BrokenController; def", "ok.rb": source}),
            {
                "broken.rb": None,
                "ok.rb": [{"action": "index", "line": 5, "calls": []}],
            },
        )
