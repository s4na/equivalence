// Package probe is copied to a temporary package in a trusted Go test module.
package probe

import (
	"bytes"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"reflect"
	"runtime"
	"strconv"
	"strings"
	"sync"
)

type Event struct {
	File  string            `json:"file,omitempty"`
	Line  int               `json:"line,omitempty"`
	Phase string            `json:"phase"`
	Text  string            `json:"text,omitempty"`
	Vars  map[string]string `json:"vars,omitempty"`
}
type Record struct {
	Path     string  `json:"path"`
	Pattern  string  `json:"pattern"`
	Status   int     `json:"status"`
	Location string  `json:"location"`
	Body     []byte  `json:"body"`
	Events   []Event `json:"events"`
	Partial  bool    `json:"partial"`
}

var mu sync.Mutex
var active *Record
var owner string

func current() string {
	var buf [64]byte
	n := runtime.Stack(buf[:], false)
	return strings.Fields(string(buf[:n]))[1]
}

// Do not call application String or MarshalJSON methods. Object references
// are identity tokens, not equality checks on the contents of mutable state.
func stamp(v reflect.Value) string {
	if !v.IsValid() {
		return ""
	}
	switch v.Kind() {
	case reflect.Int, reflect.Int8, reflect.Int16, reflect.Int32, reflect.Int64:
		return fmt.Sprintf("n:%d", v.Int())
	case reflect.Uint, reflect.Uint8, reflect.Uint16, reflect.Uint32, reflect.Uint64:
		return fmt.Sprintf("n:%d", v.Uint())
	case reflect.String:
		return fmt.Sprintf("s:%x", sha256.Sum256([]byte(v.String())))
	case reflect.Slice:
		if v.Type().Elem().Kind() == reflect.Uint8 {
			return fmt.Sprintf("bytes:%x", sha256.Sum256(v.Bytes()))
		}
		if v.Len() > 0 {
			return fmt.Sprintf("slice:%s:%x:%d", v.Type().Elem(), v.Pointer(), v.Len())
		}
	case reflect.Pointer, reflect.Map:
		if !v.IsNil() {
			return fmt.Sprintf("ref:%s:%x", v.Type(), v.Pointer())
		}
	case reflect.Struct:
		if v.Type() == reflect.TypeOf(bytes.Buffer{}) && v.CanInterface() {
			buf := v.Interface().(bytes.Buffer)
			return fmt.Sprintf("bytes:%x", sha256.Sum256(buf.Bytes()))
		}
		h := sha256.New()
		for i := 0; i < v.NumField(); i++ {
			if !v.Type().Field(i).IsExported() {
				continue
			}
			fmt.Fprintf(h, "%d=%s;", i, stamp(v.Field(i)))
		}
		return fmt.Sprintf("aggregate:%s:%x", v.Type(), h.Sum(nil))
	}
	return ""
}

func Mark(file string, line int, phase, code string, values ...any) {
	mu.Lock()
	defer mu.Unlock()
	if active == nil {
		return
	}
	if len(active.Events) >= 50000 || current() != owner {
		active.Partial = true
		return
	}
	e := Event{File: file, Line: line, Phase: phase, Text: code, Vars: map[string]string{}}
	for i := 0; i < len(values); i += 2 {
		key := values[i].(string)
		value := reflect.ValueOf(values[i+1])
		e.Vars[key] = stamp(value)
		if value.Kind() == reflect.Struct {
			for j := 0; j < value.NumField(); j++ {
				ft := value.Type().Field(j)
				if ft.IsExported() && ft.Type.Kind() == reflect.Slice && value.Field(j).Len() > 0 {
					e.Vars[key+"."+ft.Name] = stamp(value.Field(j))
				}
			}
		}
	}
	active.Events = append(active.Events, e)
}

func Observe[T any](kind string, value T) T {
	Mark("", 0, "operation", kind, "argument", value)
	return value
}

func Leave() { Mark("", 0, "leave", "") }

type recorder struct {
	*httptest.ResponseRecorder
	committed      bool
	limit, written int64
}

func (r *recorder) commit(code int) {
	if r.committed {
		return
	}
	r.committed = true
	r.limit = -1
	if n, err := strconv.ParseInt(r.Header().Get("Content-Length"), 10, 64); err == nil && n >= 0 {
		r.limit = n
	}
	r.ResponseRecorder.WriteHeader(code)
}

func (r *recorder) check(size int) error {
	r.commit(http.StatusOK)
	if size == 0 {
		return nil
	}
	if r.Code < 200 || r.Code == http.StatusNoContent || r.Code == http.StatusNotModified {
		return http.ErrBodyNotAllowed
	}
	r.written += int64(size)
	if r.limit >= 0 && r.written > r.limit {
		return http.ErrContentLength
	}
	return nil
}

func (r *recorder) Write(b []byte) (int, error) {
	if err := r.check(len(b)); err != nil {
		return 0, err
	}
	Mark("", 0, "write", "body")
	return r.ResponseRecorder.Write(b)
}
func (r *recorder) WriteString(s string) (int, error) {
	if err := r.check(len(s)); err != nil {
		return 0, err
	}
	Mark("", 0, "write", "body")
	return r.ResponseRecorder.WriteString(s)
}
func (r *recorder) WriteHeader(code int) {
	if r.committed {
		return
	}
	Mark("", 0, "write", "status")
	// Informational responses do not commit the final status, except upgrades.
	if code >= 100 && code < 200 && code != http.StatusSwitchingProtocols {
		return
	}
	r.commit(code)
}

func (r *recorder) Flush() {
	r.commit(http.StatusOK)
	r.ResponseRecorder.Flush()
}

func Run(h http.Handler, paths []string, destination string) error {
	var records []*Record
	for _, path := range paths {
		req := httptest.NewRequest("GET", path, nil)
		req.Host = "localhost"
		w := httptest.NewRecorder()
		rec := &Record{Path: path}
		mu.Lock()
		active = rec
		owner = current()
		mu.Unlock()
		h.ServeHTTP(&recorder{ResponseRecorder: w}, req)
		mu.Lock()
		active = nil
		mu.Unlock()
		rec.Pattern = req.Pattern
		rec.Status = w.Code
		rec.Location = w.Result().Header.Get("Location")
		rec.Body = w.Body.Bytes()
		records = append(records, rec)
	}
	b, err := json.Marshal(records)
	if err != nil {
		return err
	}
	return os.WriteFile(destination, b, 0600)
}
