"""Resolve registered handlers and response writers without running the app."""

import tempfile
import unittest
from pathlib import Path

from equivalence.boundaries import Operation
from equivalence.go_boundaries import ambiguous, go_candidates


class GoBoundaries(unittest.TestCase):
    def test_specific_dispatch_and_response_destination(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "go.mod").write_text("module example.invalid/service\n")
            (root / "routes.go").write_text("""
                package service
                import ("net/http"; "encoding/json"; "io")
                func init() {
                    http.HandleFunc("GET /items/{sku}", show())
                    http.Handle("GET /items/new", http.HandlerFunc(create))
                    http.HandleFunc("POST /items/new", create)
                    http.HandleFunc("GET /tags/new", create)
                    http.Handle("/", http.NotFoundHandler())
                    panic("must never run")
                }
                func show() http.HandlerFunc {
                    return func(out http.ResponseWriter, r *http.Request) {
                        json.NewEncoder(io.Discard).Encode(map[string]int{"debug": 1})
                        json.NewEncoder(out).Encode(map[string]int{"price": 10})
                    }
                }
                func create(out http.ResponseWriter, r *http.Request) {
                    json.NewEncoder(out).Encode(map[string]int{"stock": 2})
                }
            """)
            variable = go_candidates(root, "GET /items/:")
            specific = go_candidates(root, "GET /items/new")

        self.assertEqual(variable.gaps, [])
        self.assertEqual(set(variable.sites), {Operation("http", "field", "/price")})
        self.assertEqual(variable.overlaps, ["GET /items/new"])
        self.assertTrue(
            ambiguous({"method": "GET", "path": "/items/new?a=b"}, variable.overlaps)
        )
        self.assertFalse(
            ambiguous({"method": "GET", "path": "/items/42"}, variable.overlaps)
        )
        self.assertEqual(specific.gaps, [])
        self.assertEqual(specific.overlaps, [])
        self.assertEqual(set(specific.sites), {Operation("http", "field", "/stock")})

    def test_unverified_writer_and_duplicate_registration(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "go.mod").write_text("module example.invalid/service\n")
            (root / "routes.go").write_text("""
                package service
                import ("net/http"; "encoding/json"; "io")
                func setup(mux *http.ServeMux) {
                    mux.HandleFunc("GET /items/{key}", show)
                    mux.Handle("GET /items/{id}", http.HandlerFunc(show))
                    mux.HandleFunc("GET /status", show)
                }
                func show(out http.ResponseWriter, r *http.Request) {
                    var sink io.Writer = io.Discard
                    json.NewEncoder(sink).Encode(map[string]int{"counter": 7})
                }
            """)
            duplicate = go_candidates(root, "GET /items/:")
            status = go_candidates(root, "GET /status")
        self.assertFalse(duplicate.sites)
        self.assertTrue(
            ambiguous({"method": "GET", "path": "/items/2"}, duplicate.overlaps)
        )
        self.assertFalse(status.sites)
        self.assertIn("unverified Go JSON writer", status.gaps[0])

    def test_response_writer_must_be_the_original_handler_parameter(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "go.mod").write_text("module example.invalid/service\n")
            (root / "routes.go").write_text("""
                package service
                import ("net/http"; "net/http/httptest"; "encoding/json")
                func setup() {
                    http.HandleFunc("GET /capture", func(w http.ResponseWriter, r *http.Request) {
                        var sink http.ResponseWriter = httptest.NewRecorder()
                        json.NewEncoder(sink).Encode(map[string]int{"ignored": 1})
                        { w := sink; json.NewEncoder(w).Encode(map[string]int{"shadow": 2}) }
                        json.NewEncoder(w).Encode(map[string]int{"sent": 3})
                    })
                    http.HandleFunc("GET /changed", func(w http.ResponseWriter, r *http.Request) {
                        w = httptest.NewRecorder()
                        json.NewEncoder(w).Encode(map[string]int{"buffer": 4})
                    })
                }
            """)
            captured = go_candidates(root, "GET /capture")
            changed = go_candidates(root, "GET /changed")
        self.assertEqual(set(captured.sites), {Operation("http", "field", "/sent")})
        self.assertEqual(len(captured.gaps), 2)
        self.assertFalse(changed.sites)
        self.assertIn("unverified Go JSON writer", changed.gaps[0])

    def test_unchecked_package_may_contain_another_registration(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "go.mod").write_text("module example.invalid/service\n")
            (root / "routes.go").write_text("""
                package service
                import "net/http"
                func setup() {
                    http.HandleFunc("GET /items/{key}", func(w http.ResponseWriter, r *http.Request) {})
                }
            """)
            (root / "constants.go").write_text("package service\nconst Size = 1\n")
            (root / "other").mkdir()
            (root / "other/routes.go").write_text("""
                package other
                import _ "example.invalid/no-dependency"
            """)
            result = go_candidates(root, "GET /items/:")
        self.assertEqual(result.gaps, ["unresolved Go package for other/routes.go"])
