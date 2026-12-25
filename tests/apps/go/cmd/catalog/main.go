// Command catalog exercises the catalog handler through Go's HTTP mux.
package main

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"

	"example.invalid/parcel/internal/adapter"
	"example.invalid/parcel/internal/transport"
)

func main() {
	port := adapter.New(os.Stdin, os.Stdout)
	mux := http.NewServeMux()
	mux.HandleFunc("GET /catalog/{shade}", transport.Catalog(port))
	var path string
	for port.Read(&path) == nil {
		w := httptest.NewRecorder()
		mux.ServeHTTP(w, httptest.NewRequest("GET", path, nil))
		port.Send([]any{"response", []any{w.Code, json.RawMessage(w.Body.Bytes())}})
	}
}
