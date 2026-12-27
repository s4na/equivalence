"""SQLite candidates are scoped to verified generated applications."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from equivalence.model import Unsupported
from equivalence.shifter_guards import disabled_statuses
from equivalence.shifter_sqlite import describe, http_status


class SQLiteCandidates(unittest.TestCase):
    def test_json_and_path_command_omits_values(self):
        command = {
            "sql": "UPDATE pages SET size = ? WHERE id = ?",
            "bindings": [{"field": "size"}, {"path": "id"}],
            "input": {
                "fields": [{"name": "size", "kind": "integer"}],
                "strict": True,
                "failure": {"status": 422},
            },
            "failure": {"status": 409, "message": "failure details"},
            "zero_rows": {"status": 404},
        }
        endpoint = {"kind": "exec", "exec": command}
        self.assertEqual(
            describe(endpoint),
            {
                "operation": "update",
                "path_bindings": 1,
                "json_bindings": 1,
                "strict_json": True,
                "failure_status": 409,
                "invalid_json_status": 422,
                "zero_rows_status": 404,
            },
        )
        command["input"]["fields"][0]["name"] = "other"
        with self.assertRaises(Unsupported):
            describe(endpoint)
        del command["input"]
        with self.assertRaises(Unsupported):
            describe(endpoint)

    def test_invalid_or_partial_sql_cannot_supply_an_operation(self):
        for sql in (
            "SELECT 1; SELECT 2",
            "UPDATE pages SET size = 0",
            "SELECT * FROM pages WHERE id = ?",
            "SELECT (",
        ):
            with self.subTest(sql=sql), self.assertRaises(Unsupported):
                describe({"kind": "list", "sql": sql})
        with self.assertRaises(Unsupported):
            http_status(True)

    def test_record_actions_and_read_errors(self):
        for action, verb in (
            ("create", "insert"),
            ("update", "update"),
            ("destroy", "delete"),
        ):
            record = {"table": "pages", "action": action}
            self.assertEqual(
                describe({"kind": "write", "write": record}), {"operation": verb}
            )
        result = describe(
            {"kind": "list", "sql": "SELECT [id] FROM [pages]", "failure_status": 502}
        )
        self.assertEqual(
            result, {"operation": "select", "path_bindings": 0, "failure_status": 502}
        )
        self.assertIsNone(describe({"kind": "empty"}))

    def test_every_generated_handler_needs_its_own_write_guard(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        main = directory / "main.go"
        main.write_text(
            "func (app application) endpoint1(w http.ResponseWriter, r *http.Request) {\n"
            "\tif !app.write {\n\t\tw.WriteHeader(http.StatusServiceUnavailable)\n\t\treturn\n\t}\n}\n"
        )
        bindings = {"a": ("endpoint1", {"kind": "exec"})}
        self.assertEqual(
            disabled_statuses(directory, "to-go", bindings), {"endpoint1": 503}
        )
        bindings["b"] = ("endpoint2", {"kind": "exec"})
        with self.assertRaises(Unsupported):
            disabled_statuses(directory, "to-go", bindings)

    def test_rails_record_guard_is_checked_before_reporting_503(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        controller = directory / "app/controllers/shifted_controller.rb"
        controller.parent.mkdir(parents=True)
        controller.write_text(
            "  def endpoint0\n    return head(:service_unavailable) unless SHIFTED_WRITES\n  end\n"
        )
        bindings = {"a": ("endpoint0", {"kind": "write"})}
        self.assertEqual(
            disabled_statuses(directory, "to-rails", bindings), {"endpoint0": 503}
        )
        controller.write_text(controller.read_text().replace("unless", "if"))
        with self.assertRaises(Unsupported):
            disabled_statuses(directory, "to-rails", bindings)
