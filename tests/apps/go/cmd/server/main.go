// Command server dispatches a JSON array of test paths through the real router.
package main

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"

	api "example.invalid/parcel/internal/transport"
)

func main() {
	http.HandleFunc("GET /quotes/{size}", api.Quote)
	http.HandleFunc("GET /availability/{size}", api.Availability)

	var paths []string
	if err := json.NewDecoder(os.Stdin).Decode(&paths); err != nil {
		panic(err)
	}
	out := json.NewEncoder(os.Stdout)
	for _, path := range paths {
		response := httptest.NewRecorder()
		http.DefaultServeMux.ServeHTTP(response, httptest.NewRequest("GET", path, nil))
		if err := out.Encode([]any{response.Code, json.RawMessage(response.Body.Bytes())}); err != nil {
			panic(err)
		}
	}
}
