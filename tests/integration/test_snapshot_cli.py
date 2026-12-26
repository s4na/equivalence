"""Compare committed SQLite values through a separate read-only connection."""

import json
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from equivalence.snapshots import evidence


def capture(path, change, start=4):
    def read():
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as reader:
            reader.row_factory = sqlite3.Row
            rows = reader.execute("SELECT code, units FROM bins")
            return {"bins": {r["code"]: dict(r) for r in rows}}

    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE bins(code TEXT PRIMARY KEY, units INTEGER)")
        db.execute("INSERT INTO bins VALUES ('a', ?)", (start,))
        db.commit()
        before = read()
        request = {"method": "POST", "path": "/reserve", "body": {"units": 1}}
        db.execute(
            "UPDATE bins SET units = units - ? WHERE code = 'a'",
            (request["body"]["units"],),
        )
        if change == "rollback":
            db.rollback()
        else:
            db.commit()
        return {
            **evidence({"bins": ["code", "units"]}, before, read()),
            "request": request,
            "http": {"status": 204, "body": None},
        }


class SnapshotCLI(unittest.TestCase):
    def test_hidden_rollback_and_fixture_skew(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for side in ("left", "right"):
            cases = {
                "commit": capture(root / (side + "-1"), "commit"),
                "lost": capture(
                    root / (side + "-2"), "rollback" if side == "right" else "commit"
                ),
                "skew": capture(
                    root / (side + "-3"), "commit", 4 if side == "left" else 5
                ),
            }
            (root / side).write_text(json.dumps(cases))
        labels = {
            "commit": {"http": "match", "state": "match"},
            "lost": {"http": "match", "state": "different"},
            # A fixture error must withhold credit for the expected match.
            "skew": {"http": "match", "state": "match"},
        }
        (root / "expected").write_text(json.dumps(labels))
        run = subprocess.run(
            [
                "equiv",
                "flows",
                "--left",
                "left",
                "--right",
                "right",
                "--json",
                "out",
                "--expected",
                "expected",
            ],
            cwd=root,
            check=False,
            text=True,
            capture_output=True,
        )
        self.assertEqual(run.returncode, 1, run.stderr)
        report = json.loads((root / "out").read_text())
        score = report["accuracy"]["overall"]
        self.assertEqual(
            (score["tp"], score["tn"], score["unknown_negative"]), (1, 3, 2)
        )
        matched, lost, skew = report["observations"]
        self.assertEqual(matched["result"], "match")
        self.assertEqual(lost["layers"]["http"]["result"], "match")
        self.assertEqual(lost["layers"]["state"]["paths"], ["/bins"])
        self.assertEqual(lost["result"], "different")
        self.assertEqual(skew["result"], "unknown")
        self.assertIn("initial", skew["reason"])
