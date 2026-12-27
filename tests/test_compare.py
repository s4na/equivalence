import json
import shutil
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from equivalence import Unsupported, compare
from equivalence.cli import main

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


class Endpoints(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ruby = shutil.copytree(EXAMPLES / "ruby", self.root / "ruby")
        self.go = shutil.copytree(EXAMPLES / "go", self.root / "go")
        self.controller = self.ruby / "app/controllers/numbers_controller.rb"
        self.source = self.go / "main.go"

    def one(self):
        return compare(self.ruby, self.go, ["/scale/:arg"])["endpoints"][0]

    def edit(self, path, old, new):
        code = path.read_text()
        self.assertIn(old, code)
        path.write_text(code.replace(old, new))

    def test_discovery_and_witness(self):
        report = compare(self.ruby, self.go)
        self.assertEqual(report["counts"], {"equivalent": 1, "different": 1})
        first, second = report["endpoints"]
        self.assertEqual(first["inputs"]["path2"], [-2147483648, 2147483647])
        self.assertEqual(first["calls"][1], [("scale", "expand")])
        self.assertEqual(second["witness"], {"path2": 5})
        self.assertEqual(second["probes"][0], second["witness"])
        self.assertEqual(second["paths"], [2, 1])

    def test_boolean_response_probes(self):
        self.edit(
            self.controller,
            "(x + 2) * 3",
            "x >= 23 && -17 < params[:offset].to_i",
        )
        self.edit(
            self.source,
            'json.NewEncoder(w).Encode(map[string]int64{"value": expand(x)})',
            'y, _ := strconv.ParseInt(r.URL.Query().Get("offset"), 10, 8)\n'
            'json.NewEncoder(w).Encode(map[string]bool{"value": x > 22 && y >= -16})',
        )
        row = self.one()
        self.assertEqual(row["result"], "equivalent", row)
        self.assertEqual(row["paths"], [1, 1])
        pairs = {(p["path2"], p["query.offset"]) for p in row["probes"]}
        self.assertTrue({(n, 0) for n in (21, 22, 23, 24)} <= pairs)
        self.assertTrue({(0, n) for n in (-18, -17, -16, -15)} <= pairs)
        self.assertNotIn((0, 23), pairs)
        self.assertNotIn((-17, 0), pairs)
        self.assertTrue(all(-128 <= offset <= 127 for _, offset in pairs))

    def test_signed_branch_threshold(self):
        self.edit(self.controller, ">= 5", ">= -28")
        row = compare(self.ruby, self.ruby, ["/step/:n"])["endpoints"][0]
        self.assertEqual(row["result"], "equivalent", row)
        probes = {p["path2"] for p in row["probes"]}
        self.assertTrue({-29, -28, -27} <= probes)
        self.assertNotIn(28, probes)

    def test_probes_in_helper_condition_only(self):
        self.edit(
            self.source, "return 3*y + 6", "if y == 41 { return y }; return y + 12"
        )
        row = compare(self.go, self.go, ["/scale/:arg"])["endpoints"][0]
        self.assertEqual(row["result"], "equivalent", row)
        probes = {p["path2"] for p in row["probes"]}
        self.assertTrue({40, 41, 42} <= probes)
        self.assertNotIn(12, probes)

    def test_response_probe_limit_preserves_witness(self):
        expr = " || ".join(f"x == {n}" for n in range(10, 130, 10))
        self.edit(self.controller, "(x + 2) * 3", expr + " || x == 127")
        self.edit(self.source, ", 10, 32)", ", 10, 8)")
        self.edit(
            self.source, 'int64{"value": expand(x)}', 'bool{"value": ' + expr + "}"
        )
        row = self.one()
        self.assertEqual(row["result"], "different", row)
        self.assertEqual(row["witness"], {"path2": 127})
        self.assertEqual(row["probes"][0], row["witness"])
        self.assertEqual(len(row["probes"]), 32)
        self.assertTrue(all(-128 <= p["path2"] <= 127 for p in row["probes"]))

    def test_parse_guard_must_only_handle_the_error_path(self):
        original = self.source.read_text()
        for condition in ("err == nil", "err != nil || x == 0"):
            with self.subTest(condition=condition):
                self.source.write_text(original.replace("err != nil", condition))
                row = self.one()
                self.assertEqual(row["result"], "unknown")
                self.assertIn("unmodeled parse error", row["reason"])

    def test_shared_domain_and_overflow(self):
        self.edit(self.source, ", 10, 32)", ", 10, 64)")
        result = self.one()
        self.assertEqual(result["result"], "different")
        x = result["witness"]["path2"]
        self.assertFalse(-(2**63) <= (x + 2) * 3 < 2**63)

    def test_routing_metadata(self):
        for key in ("action", "controller", "format"):
            with self.subTest(key=key):
                self.controller.write_text(
                    (EXAMPLES / "ruby/app/controllers/numbers_controller.rb")
                    .read_text()
                    .replace("params[:n]", f"params[:{key}]")
                )
                self.source.write_text(
                    (EXAMPLES / "go/main.go")
                    .read_text()
                    .replace('r.PathValue("value")', f'r.URL.Query().Get("{key}")')
                )
                self.assertEqual(self.one()["result"], "unknown")

    def test_negative_division(self):
        self.edit(self.controller, "(x + 2) * 3", "x / 2")
        self.edit(self.source, "3*y + 6", "y / 2")
        witness = self.one()["witness"]["path2"]
        self.assertTrue(witness < 0 and witness % 2 == 1)

    def test_json_keys(self):
        original = self.controller.read_text()
        for key in ['"value" =>', "'value' =>", ":value =>", '"value":']:
            with self.subTest(key=key):
                self.controller.write_text(original.replace("value:", key))
                self.assertEqual(self.one()["result"], "equivalent")

    def test_unknown_json_keys(self):
        original = self.controller.read_text()
        for key in [
            '"#{name}" =>',
            "name =>",
            '"value" => 1, value:',
            "value: , other:",
        ]:
            with self.subTest(key=key):
                self.controller.write_text(original.replace("value:", key))
                self.assertEqual(self.one()["result"], "unknown")

    def test_json_map_conversions(self):
        code = self.source.read_text()
        for typ, expr in [
            ("float64", "9007199254740993"),
            ("json.Number", '"1"'),
            ("any", "1"),
        ]:
            with self.subTest(typ=typ):
                self.source.write_text(
                    code.replace(
                        'int64{"value": expand(x)}', typ + '{"value": ' + expr + "}"
                    )
                )
                self.assertEqual(self.one()["result"], "unknown")
        self.source.write_text(
            code.replace('int64{"value": expand(x)}', 'string{"value": "1"}')
        )
        self.edit(self.controller, "(x + 2) * 3", '"1"')
        self.assertEqual(self.one()["result"], "equivalent")

    def test_class_method_has_no_controller_binding(self):
        self.edit(self.controller, "x = params[:n].to_i", "x = Reader.value")
        reader = self.controller.with_name("reader.rb")
        reader.write_text("class Reader; def self.value; params[:n].to_i; end; end")
        self.assertEqual(self.one()["result"], "unknown")
        self.edit(reader, "self.value; params[:n].to_i", "self.value(number); number")
        self.edit(self.controller, "Reader.value", "Reader.value(params[:n].to_i)")
        self.assertEqual(self.one()["result"], "equivalent")

    def test_endless_helper_keeps_its_unary_operator(self):
        self.edit(self.controller, "(x + 2)", "(adjust(x) + 2)")
        self.edit(self.controller, "def step", "def adjust(y) = -y\n  def step")
        self.assertEqual(self.one()["result"], "different")

    def test_request_binding_in_helpers(self):
        self.edit(self.controller, "x = params[:n].to_i", "x = extract(0)")
        self.edit(
            self.controller,
            "def step",
            "def extract(params); params[:n].to_i; end\n  def step",
        )
        self.assertEqual(self.one()["result"], "unknown")
        self.edit(self.controller, "extract(params)", "extract(unused)")
        self.assertEqual(self.one()["result"], "equivalent")

    def test_bodyless_responses_are_unknown(self):
        code = self.source.read_text()
        for status in (204, 205, 304):
            with self.subTest(status=status):
                self.source.write_text(
                    code.replace(
                        "json.NewEncoder(w)",
                        f"w.WriteHeader({status}); json.NewEncoder(w)",
                    )
                )
                self.assertEqual(self.one()["result"], "unknown")
        self.source.write_text(code)
        self.edit(self.controller, "(x + 2) * 3 }", "(x + 2) * 3 }, status: 204")
        self.assertEqual(self.one()["result"], "unknown")

    def test_effect_is_unknown(self):
        self.edit(self.controller, "x = params", "record_event()\n    x = params")
        self.assertEqual(self.one()["result"], "unknown")

    def test_status_is_observable(self):
        self.edit(self.controller, "(x + 2) * 3 }", "(x + 2) * 3 }, status: :created")
        self.assertEqual(self.one()["result"], "different")

    def test_adapter_specific_placeholders(self):
        self.edit(self.source, "/scale/{value}", "/scale/:value")
        self.assertEqual(self.one()["result"], "unknown")
        self.edit(self.source, "/scale/:value", "/scale/{value}")
        self.edit(self.ruby / "config/routes.rb", "/scale/:n", "/scale/{n}")
        row = compare(self.ruby, self.go, ["/scale/{n}"])["endpoints"][0]
        self.assertEqual(row["result"], "unknown")

    def test_unverified_rails_draw(self):
        routes = self.ruby / "config/routes.rb"
        source = routes.read_text()
        for opener in ("if false", "def unused"):
            with self.subTest(opener=opener):
                routes.write_text(f"{opener}\n{source}\nend\n")
                self.assertEqual(self.one()["reason"], "unverified route activation")
        routes.write_text(source.replace("Rails.application.routes", "another_router"))
        self.assertEqual(self.one()["reason"], "unverified route activation")

    def test_unverified_go_registration(self):
        call = 'http.HandleFunc("GET /scale/{value}", scale)'
        for replacement in [
            "if false { " + call + " }",
            "return; " + call,
            "}\nfunc unused() { " + call,
        ]:
            with self.subTest(replacement=replacement):
                self.edit(self.source, call, replacement)
                row = self.one()
                self.assertEqual(row["result"], "unknown")
                self.assertEqual(row["reason"], "unverified route activation")
                self.edit(self.source, replacement, call)

    def test_unselected_literal_can_override_wildcard(self):
        self.edit(
            self.source,
            "func main() {",
            'func main() {\nhttp.HandleFunc("GET /scale/5", step)',
        )
        self.assertEqual(self.one()["result"], "unknown")
        self.assertEqual(self.one()["reason"], "overlapping route patterns")
        report = compare(self.ruby, self.go, ["/step/:n"])
        self.assertEqual(report["counts"], {"different": 1})

    def test_rails_overlap(self):
        self.edit(
            self.ruby / "config/routes.rb",
            "routes.draw do",
            "routes.draw do\n  get '/scale/5', to: 'numbers#step'",
        )
        self.assertEqual(self.one()["reason"], "overlapping route patterns")

    def test_ambiguous_and_missing(self):
        self.edit(
            self.source,
            'http.HandleFunc("GET /scale/{value}", scale)',
            'http.HandleFunc("GET /scale/{value}", scale)\nhttp.HandleFunc("GET /scale/{other}", scale)',
        )
        self.assertEqual(self.one()["result"], "unknown")
        self.assertEqual(
            compare(self.go, self.go, ["/absent"])["counts"], {"unknown": 1}
        )
        with self.assertRaises(Unsupported):
            compare(self.go, self.go, ["/../missing"])

    def test_two_sources_same_language(self):
        for folder in (self.ruby, self.go):
            self.assertEqual(compare(folder, folder)["counts"], {"equivalent": 2})

    def test_cli(self):
        out = self.root / "out.json"
        html = self.root / "out.html"
        with redirect_stdout(StringIO()):
            status = main(
                [
                    "compare",
                    "--left",
                    str(self.ruby),
                    "--right",
                    str(self.go),
                    "--endpoint",
                    "GET /step/:n, /scale/:n",
                    "--endpoint",
                    "/step/{arg}",
                    "--json",
                    str(out),
                    "--html",
                    str(html),
                ]
            )
        self.assertEqual(status, 1)
        report = json.loads(out.read_text())
        self.assertEqual(len(report["endpoints"]), 2)
        self.assertNotIn(str(self.root), html.read_text())
        self.assertEqual(out.stat().st_mode & 0o077, 0)
