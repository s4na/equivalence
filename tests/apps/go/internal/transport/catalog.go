package transport

import (
	"encoding/json"
	"net/http"
	"regexp"

	"example.invalid/parcel/internal/application"
)

var validColor = regexp.MustCompile("^[a-z]+$")

func Catalog(store application.Storage) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		color := r.PathValue("shade")
		var ack bool
		store.Call("application", map[string]string{"color": color}, &ack, "request")
		if !validColor.MatchString(color) {
			w.WriteHeader(422)
			json.NewEncoder(w).Encode(map[string]string{"error": "color"})
			return
		}
		json.NewEncoder(w).Encode(map[string][]string{"titles": application.Catalog(store, color)})
	}
}
