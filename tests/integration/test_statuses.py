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

    def test_forwarded_statuses_keep_call_and_response_locations(self):
        source = """class ReceiptsController
  def show(fallback)
    finish(:accepted)
    self.reply(ready? ? 201 : fallback)
    finish(fallback)
  end

  private

  def finish(value)
    head value
  end

  def reply(code)
    render json: payload, status: code
  end
end"""
        show, finish, reply = scan({"a.rb": source})["a.rb"]
        head = {"method": "head", "via": "finish", "response_line": 11}
        render = {"method": "render", "via": "reply", "response_line": 15}
        self.assertEqual(
            show["calls"],
            [
                {**head, "line": 3, "status": "accepted"},
                {**render, "line": 4, "status": "201"},
                {**render, "line": 4, "status": None},
                {**head, "line": 5, "status": None},
            ],
        )
        self.assertEqual(
            finish["calls"], [{"method": "head", "line": 11, "status": None}]
        )
        self.assertEqual(
            reply["calls"], [{"method": "render", "line": 15, "status": None}]
        )

    def test_forwarding_requires_a_local_call_with_one_positional_argument(self):
        source = """class ReceiptsController
  def show
    other.finish(:gone)
    finish(code: :gone)
    finish(:gone, :ok)
    finish(*codes)
    finish(:gone) { note }
    callback = -> { finish(:gone) }
  end

  def finish(code) = head(code)
end
class ReportsController
  def index = finish(:gone)
end"""
        show, _, index = scan({"a.rb": source})["a.rb"]
        self.assertEqual(show["calls"], [])
        self.assertEqual(index["calls"], [])

    def test_only_unambiguous_helpers_forward_an_unchanged_parameter(self):
        helpers = {
            "reassigned.rb": "def finish(code); code = :ok; head code; end",
            "nonfinal.rb": "def finish(code); head code; log; end",
            "optional.rb": "def finish(code = :ok) = head(code)",
            "duplicate.rb": "def finish(c) = head(c)\n  def finish(c) = head(c)",
            "conditional.rb": "if enabled?; def finish(c) = head(c); end",
            "override.rb": "def finish(c) = head(c)\n  if enabled?; def finish(c) = head(:ok); end",
            "logical.rb": "def finish(code); code ||= :ok; head code; end",
            "targets.rb": "def finish(code); code, other = values; head code; end",
            "block.rb": "def finish(code); [1].each { code = :ok }; head code; end",
            "options.rb": "def finish(c); render json: data, status: c, **extra; end",
            "different.rb": "def finish(code); other = :ok; head(other); end",
            "dynamic.rb": "def finish(code); head(other); end",
            "singleton.rb": "def self.finish(code) = head(code)",
            "payload.rb": "def finish(code) = render(json: { status: code })",
        }
        files = {
            name: f"""class ReceiptsController
  def show = finish(:gone)
  {helper}
end"""
            for name, helper in helpers.items()
        }
        results = scan(files)
        for name in files:
            with self.subTest(name=name):
                self.assertEqual(results[name][0]["calls"], [])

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
