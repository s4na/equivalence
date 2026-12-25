package main

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"strconv"
	"strings"

	"example.invalid/sqltrace"
)

// The trace command invokes the same mux as the server, without listening on
// a socket. Each request owns its recorder. HTTP clients cannot enable it.
type traceKey struct{}

type requestTrace struct {
	prefix string
	HTTP   map[string]any       `json:"http"`
	SQL    []sqltrace.Statement `json:"sql"`
	Params map[string]any       `json:"params"`
	Steps  map[string]any       `json:"steps"`
	Links  map[string][]string  `json:"links"`
}

func traceFor(ctx context.Context) *requestTrace {
	t, _ := ctx.Value(traceKey{}).(*requestTrace)
	return t
}

func (t *requestTrace) number(name string, value int, valid bool) {
	if t != nil {
		if valid {
			t.Params[name] = value
		} else {
			t.Params[name] = nil
		}
	}
}

// Source names are annotations at the places that assemble the values.
func from[T any](t *requestTrace, key string, value T, sources ...string) T {
	if t != nil {
		t.Links[key] = sources
	}
	return value
}

func traceRequests(handler http.Handler, input io.Reader, output io.Writer) error {
	lines := bufio.NewScanner(input)
	encoder := json.NewEncoder(output)
	for lines.Scan() {
		var spec struct {
			Method string
			Path   string
			Member *int
			Data   *string
		}
		if err := json.Unmarshal(lines.Bytes(), &spec); err != nil {
			return err
		}
		if spec.Method == "" || !strings.HasPrefix(spec.Path, "/") {
			return errors.New("expected a method and local path")
		}
		var body io.Reader
		if spec.Data != nil {
			body = strings.NewReader(*spec.Data)
		}
		req, err := http.NewRequest(spec.Method, spec.Path, body)
		if err != nil {
			return err
		}
		req.RequestURI = req.URL.RequestURI()
		if spec.Member != nil {
			req.Header.Set("X-Member-Id", strconv.Itoa(*spec.Member))
		}
		if spec.Data != nil {
			req.Header.Set("Content-Type", "application/json")
		}

		t := &requestTrace{
			prefix: os.Getenv("TRACE_PREFIX"), Params: map[string]any{},
			Steps: map[string]any{}, Links: map[string][]string{},
		}
		w := httptest.NewRecorder()
		ctx, queries := sqltrace.Capture(req.Context())
		handler.ServeHTTP(w, req.WithContext(context.WithValue(ctx, traceKey{}, t)))
		t.SQL = queries.Statements()
		if w.Code >= 400 {
			clear(t.Links)
		}
		t.HTTP = map[string]any{"status": w.Code, "body": json.RawMessage(w.Body.Bytes())}
		if err := encoder.Encode(t); err != nil {
			return err
		}
	}
	return lines.Err()
}
