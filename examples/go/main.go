package main

import (
	"encoding/json"
	"net/http"
	"strconv"
)

func main() {
	http.HandleFunc("GET /scale/{value}", scale)
	http.HandleFunc("GET /step/{value}", step)
}
func scale(w http.ResponseWriter, r *http.Request) {
	x, err := strconv.ParseInt(r.PathValue("value"), 10, 32)
	if err != nil {
		http.Error(w, "invalid number", 400)
		return
	}
	json.NewEncoder(w).Encode(map[string]int64{"value": expand(x)})
}
func expand(y int64) int64 { return 3*y + 6 }
func step(w http.ResponseWriter, r *http.Request) {
	x, err := strconv.ParseInt(r.PathValue("value"), 10, 32)
	if err != nil {
		http.Error(w, "invalid number", 400)
		return
	}
	json.NewEncoder(w).Encode(map[string]bool{"active": x > 5})
}
