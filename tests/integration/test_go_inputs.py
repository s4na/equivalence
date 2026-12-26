"""Exercise real query and conversion methods through the Go overlay."""

import base64
import hashlib
import tempfile
import unittest
from pathlib import Path

from equivalence.execute import go_run

APP = """package main
import (
    "fmt"
    "net/http"
    "net/url"
    num "strconv"
)

func main() {
    http.HandleFunc("GET /probe", observe)
}

type other struct{}
func (other) Atoi(text string) string { return text }
func (other) Get(key string) string { return key }

func observe(w http.ResponseWriter, req *http.Request) {
    hits := 0
    key := func() string { hits++; return "n" }
    n, err := num.ParseInt(req.URL.Query().Get(key()), 10, 8)
    values := req.URL.Query()
    alias := values
    if false && alias.Get("never") != "" { panic("unexpected read") }
    if num := (other{}); num.Atoi(num.Get("other")) != "other" { panic("shadow") }
    _ = req.Header.Get("n")
    changed := req.URL.Query()
    changed = url.Values{"n":{"1234"}}
    _ = changed.Get("n")
    loop := req.URL.Query()
    for _, loop = range []url.Values{changed} { _ = loop.Get("n") }
    b, _ := num.ParseBool(alias.Get("flag"))
    a, _ := num.Atoi(values.Get("count"))
    fmt.Fprintf(w, "%d %t %d %d %t", n, b, a, hits, err != nil)
}
"""


def digest(value):
    return "s:" + hashlib.sha256(value.encode()).hexdigest()


class GoInputs(unittest.TestCase):
    def test_observe_actual_calls_once(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "go.mod").write_text("module example.invalid/probe\n\ngo 1.23\n")
            (root / "main.go").write_text(APP)
            ok, bad = go_run(
                root,
                ["/probe?n=-4&n=2&flag=false&count=0", "/probe?n=300&flag=off"],
            )

        self.assertEqual(base64.b64decode(ok["body"]), b"-4 false 0 1 false")
        self.assertEqual(base64.b64decode(bad["body"]), b"127 false 0 1 true")
        for record in (ok, bad):
            self.assertFalse(record["partial"])
            self.assertEqual(
                [op["op"] for op in record["observations"]],
                ["read", "ParseInt", "read", "ParseBool", "read", "Atoi"],
            )
        self.assertEqual(
            ok["observations"][0], {"op": "read", "key": "n", "value": digest("-4")}
        )
        self.assertEqual(
            [op["value"] for op in ok["observations"][1::2]],
            ["n:-4", "b:false", "n:0"],
        )
        errors = bad["observations"][1::2]
        self.assertEqual([op["error"] for op in errors], ["range", "syntax", "syntax"])
        self.assertEqual(
            [op["input"] for op in errors], [digest("300"), digest("off"), digest("")]
        )
        self.assertEqual([op["value"] for op in errors], ["n:127", "b:false", "n:0"])
