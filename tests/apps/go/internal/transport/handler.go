package transport

import (
	"encoding/json"
	"net/http"
	"strconv"

	service "example.invalid/parcel/internal/application"
)

func Quote(w http.ResponseWriter, r *http.Request) {
	n, err := strconv.ParseInt(r.PathValue("size"), 10, 32)
	if err != nil {
		w.WriteHeader(422)
		json.NewEncoder(w).Encode(map[string]string{"error": "units"})
		return
	}
	if !service.CanShip(n) {
		w.WriteHeader(422)
		json.NewEncoder(w).Encode(map[string]string{"error": "units"})
		return
	}
	json.NewEncoder(w).Encode(map[string]int64{"total": service.Amount(n)})
}

func Availability(w http.ResponseWriter, r *http.Request) {
	n, _ := strconv.ParseInt(r.PathValue("size"), 10, 32)
	json.NewEncoder(w).Encode(map[string]bool{"allowed": service.CanShip(n)})
}
