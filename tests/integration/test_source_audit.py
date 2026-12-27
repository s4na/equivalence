"""End-to-end labeled audit of an untrusted source tree."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path


class SourceAuditCLI(unittest.TestCase):
    def test_independent_inputs_paths_responses_and_deferred_work(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        endpoint = "GET /meters/:id"
        controller = "app/controllers/meters_controller.rb"
        job = "app/jobs/sample_job.rb"
        files = {
            "config/routes.rb": "Rails.application.routes.draw { resources :meters, only: :show }",
            controller: """raise 'never boot the application'
class MetersController < ApplicationController
  def show
    device = Meter.find(params[:id])
    render json: { label: device.name }, status: :ok
  end

  def poll
    SampleJob.perform_later
  end
end""",
            "app/models/meter.rb": "class Meter < ApplicationRecord; end",
            job: """class SampleJob < ActiveJob::Base
  def perform
    local = 5
    logger.info(local)
    publish
  end
end""",
            "config/recurring.yml": """production:
  hourly:
    class: SampleJob
    schedule: every hour
""",
        }
        for name, source in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(source)
        labels = [
            {"group": group, "fact": fact, "expected": expected}
            for group, fact, expected in (
                ("query", [endpoint, "Meter", "find"], True),
                ("path", [endpoint, "id", "/label"], True),
                ("path", [endpoint, "id", "/other"], False),
                ("status", [controller, "show", "render", "ok"], True),
                ("jobs", ["SampleJob"], True),
                ("enqueues", [controller, 9, "SampleJob"], True),
                ("calls", ["SampleJob", "publish"], True),
                ("calls", ["SampleJob", "local"], False),
                ("batches", ["hourly", 3, "SampleJob", False], True),
                ("definitions", ["hourly", job, 2], True),
            )
        ]

        def run(name, code, expected):
            out = root / f"{name}.json"
            truth = root / "labels.json"
            truth.write_text(json.dumps(expected))
            result = subprocess.run(
                [
                    "equiv",
                    "audit-rails",
                    "--root",
                    root,
                    "--json",
                    out,
                    "--endpoint",
                    endpoint,
                    "--expected",
                    truth,
                ],
                capture_output=True,
                check=False,
                text=True,
                timeout=30,
            )
            self.assertEqual(result.returncode, code, result.stderr + result.stdout)
            return json.loads(out.read_text())

        good = run("good", 0, labels)
        self.assertEqual(good["accuracy"]["mistakes"], [])
        self.assertEqual(good["accuracy"]["overall"]["tp"], 8)
        wrong = run("wrong", 1, [dict(labels[0], expected=False)])
        self.assertEqual(wrong["accuracy"]["overall"]["fp"], 1)
        self.assertEqual(good["endpoints"], wrong["endpoints"])
        missing = run(
            "missing",
            2,
            [{"group": "input", "fact": ["GET /absent", "id"], "expected": True}],
        )
        self.assertEqual(missing["accuracy"]["overall"]["unknown_positive"], 1)
        (root / controller).write_text(
            files[controller].replace(":ok", "response_code")
        )
        dynamic = run("dynamic", 2, [labels[3]])
        self.assertEqual(dynamic["accuracy"]["overall"]["unknown_positive"], 1)
        self.assertIn(
            "unresolved response status", [g["reason"] for g in dynamic["gaps"]]
        )

        (root / controller).write_text(
            files[controller]
            .replace("render json: { label: device.name }, status: :ok", "finish(:ok)")
            .replace(
                "  def poll",
                "  def finish(value) = render(json: {}, status: value)\n  def poll",
            )
        )
        forwarded = run(
            "forwarded",
            2,
            [
                labels[3],
                {
                    "group": "status",
                    "fact": [controller, "finish", "render", "ok"],
                    "expected": True,
                },
            ],
        )
        self.assertEqual(forwarded["accuracy"]["overall"]["tp"], 1)
        self.assertEqual(forwarded["accuracy"]["overall"]["unknown_positive"], 1)
        self.assertEqual(forwarded["accuracy"]["mistakes"][0]["fact"][1], "finish")
