"""Exercise schema reproduction and comparison on synthetic, local inputs."""

import json
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from equivalence.cli import main
from equivalence.schema_ddl import GUARD

RAILS = """ActiveRecord::Schema[8.1].define do
  create_table :vials do |t|
  end
  create_table :swatches do |t|
    t.integer :vial_id
    t.string :shade_code, limit: 12, null: false, default: "private"
    t.index [:vial_id, :shade_code], unique: true, name: :swatch_pair
  end
  add_foreign_key :swatches, :vials, name: :vial_link, on_delete: :cascade
  create_virtual_table :swatch_words, :fts5, ["caption", "tokenize=porter"]
end
"""
DDL = (
    GUARD
    + """CREATE TABLE "vials" (
  "id" INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL
);
CREATE TABLE "swatches" (
  "id" INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL,
  "vial_id" INTEGER,
  "shade_code" VARCHAR(12) DEFAULT 'private' NOT NULL,
  CONSTRAINT "vial_link" FOREIGN KEY ("vial_id") REFERENCES "vials" ("id") ON DELETE CASCADE
);
CREATE VIRTUAL TABLE "swatch_words" USING fts5("caption", tokenize='porter');
CREATE UNIQUE INDEX "swatch_pair" ON "swatches" ("vial_id", "shade_code");
COMMIT;
"""
)
COUNTS = {
    "tables": 2,
    "columns": 4,
    "indexes": 1,
    "foreign_keys": 1,
    "virtual_tables": 1,
}


class SchemaFiles(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.source = self.base / "rails"
        self.root = self.base / "output"
        self.schema = self.source / "db/schema.rb"
        self.rules = self.source / "config/initializers/inflections.rb"
        self.schema.parent.mkdir(parents=True)
        self.schema.write_text(RAILS)
        self.root.mkdir()
        self.sql = self.root / "schema.sql"
        self.tool = Path(sys.executable).resolve()
        self.generated(DDL)
        self.run = self.enterContext(
            patch("equivalence.shifter_source.subprocess.run", side_effect=self.rebuild)
        )

    def generated(self, script):
        self.sql.write_text(script)
        self.reference = script

    def rebuild(self, command, **opts):
        self.assertEqual(command[:3], [self.tool, "schema", "to-sqlite"])
        copied, fresh = command[3:]
        self.assertTrue(copied.is_relative_to(opts["cwd"]))
        self.assertNotEqual(copied, self.source)
        self.assertEqual(
            (copied / "db/schema.rb").read_bytes(), self.schema.read_bytes()
        )
        if self.rules.exists():
            self.assertEqual(
                (copied / "config/initializers/inflections.rb").read_bytes(),
                self.rules.read_bytes(),
            )
        self.assertTrue(fresh.is_relative_to(opts["cwd"]))
        self.assertFalse(fresh.exists())
        self.assertEqual((Path(opts["env"]["PATH"]) / "ruby").resolve(), self.tool)
        self.assertEqual(set(opts["env"]), {"PATH", "LC_ALL", "TMPDIR"})
        self.assertIs(opts["stdin"], subprocess.DEVNULL)
        self.assertIs(opts["stdout"], subprocess.DEVNULL)
        self.assertIs(opts["stderr"], subprocess.DEVNULL)
        fresh.mkdir()
        (fresh / "schema.sql").write_text(self.reference)
        return subprocess.CompletedProcess(command, 0)

    def cli(self, expected, status):
        path = self.base / "report.json"
        with redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
            code = main(
                [
                    "reproduce-shifter-schema",
                    "--root",
                    str(self.root),
                    "--source",
                    str(self.source),
                    "--shifter",
                    str(self.tool),
                    "--ruby",
                    str(self.tool),
                    "--json",
                    str(path),
                ]
            )
        self.assertEqual(path.stat().st_mode & 0o077, 0)
        data = path.read_text()
        path.unlink()
        for secret in ("swatch", "vial", "shade_code", "private", str(self.base)):
            self.assertNotIn(secret, data + out.getvalue() + err.getvalue())
        report = json.loads(data)
        self.assertEqual((code, report["result"]), (status, expected))
        self.assertEqual(out.getvalue(), f"{expected} {report.get('files', 0)}\n")
        self.assertEqual(err.getvalue(), "")
        if expected == "unknown":
            self.assertFalse({"source", "generated", "differences"} & report.keys())
        else:
            self.assertEqual(report["files"], 1)
        return report

    def test_reports_counts_after_a_private_regeneration(self):
        report = self.cli("reproduced", 0)
        self.assertEqual(report["source"], COUNTS)
        self.assertEqual(report["generated"], COUNTS)
        self.assertEqual(report["differences"], dict.fromkeys(COUNTS, 0))
        self.assertIn("unverified", report["scope"])
        self.run.assert_called_once()
        self.assertFalse(self.run.call_args.kwargs["cwd"].exists())

    def test_float_notation_and_exact_integer_defaults(self):
        for source, sql, result in (
            ("1000000000000000.0", "1e+15", "reproduced"),
            ("0.000001", "1.0e-6", "reproduced"),
            ("0.000001", "1.1e-6", "different"),
            ("9007199254740993", "9007199254740993", "reproduced"),
            ("9007199254740993", "9007199254740992", "different"),
        ):
            with self.subTest(source=source, sql=sql):
                self.schema.write_text(
                    RAILS.replace(
                        "t.string :shade_code",
                        f"t.float :distance, default: {source}\n    t.string :shade_code",
                    )
                )
                self.generated(
                    DDL.replace(
                        '"shade_code" VARCHAR',
                        f'"distance" FLOAT DEFAULT {sql},\n  "shade_code" VARCHAR',
                    )
                )
                self.cli(result, int(result == "different"))

    def test_applies_the_source_inflections(self):
        self.rules.parent.mkdir(parents=True)
        self.rules.write_text("""
            ActiveSupport::Inflector.inflections(:en) do |rule|
              rule.irregular "vial", "vialum"
            end
        """)
        self.schema.write_text(RAILS.replace("vials", "vialum"))
        self.generated(DDL.replace("vials", "vialum"))
        self.cli("reproduced", 0)

    def test_omitted_objects_are_differences_even_when_reproducible(self):
        self.generated(
            GUARD
            + """CREATE TABLE "swatches" (
  "id" INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL
);
COMMIT;
"""
        )
        report = self.cli("different", 1)
        self.assertEqual(report["source"], COUNTS)
        self.assertEqual(
            report["generated"],
            dict.fromkeys(COUNTS, 0) | {"tables": 1, "columns": 1},
        )
        self.assertEqual(
            report["differences"], dict.fromkeys(COUNTS, 1) | {"columns": 3}
        )

    def test_same_counts_do_not_hide_changed_definitions(self):
        self.generated(
            DDL.replace("VARCHAR(12)", "VARCHAR(16)")
            .replace("DELETE CASCADE", "DELETE RESTRICT")
            .replace('"vial_id", "shade_code"', '"shade_code", "vial_id"')
            .replace(", tokenize='porter'", "")
        )
        report = self.cli("different", 1)
        self.assertEqual(report["source"], COUNTS)
        self.assertEqual(report["generated"], COUNTS)
        self.assertEqual(
            report["differences"], dict.fromkeys(COUNTS, 1) | {"tables": 0}
        )

    def test_nonreproducible_output_is_unknown(self):
        self.sql.write_text(DDL.replace("VARCHAR(12)", "VARCHAR(16)"))
        self.cli("unknown", 2)
        self.run.assert_called_once()

    def test_unsupported_source_or_sql_is_unknown(self):
        self.schema.write_text(RAILS.replace('"private"', "private()"))
        self.cli("unknown", 2)
        self.schema.write_text(RAILS)
        self.generated(DDL.replace("ready = 1", "ready = 0"))
        self.cli("unknown", 2)

    def test_extra_files_are_unknown_even_if_they_reproduce(self):
        (self.root / "extra").write_text("private")

        def rebuild(command, **opts):
            result = self.rebuild(command, **opts)
            (command[-1] / "extra").write_text("private")
            return result

        self.run.side_effect = rebuild
        self.cli("unknown", 2)

    def test_generator_failures_do_not_disclose_diagnostics(self):
        self.run.side_effect = [
            subprocess.TimeoutExpired("private", 30),
            subprocess.CompletedProcess([], 1, stderr=b"private"),
        ]
        for _ in range(2):
            self.cli("unknown", 2)
