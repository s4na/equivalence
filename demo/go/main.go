// Command store runs the synthetic storefront API.
package main

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"flag"
	"io"
	"log"
	"mime"
	"net/http"
	"os"
	"strconv"
	"strings"
	"time"

	"example.invalid/sqltrace"
	"github.com/go-sql-driver/mysql"
	"github.com/redis/go-redis/v9"
)

type store struct {
	db        *sql.DB
	redis     *redis.Client
	searchURL string
}

func main() {
	trace := flag.Bool("trace", false, "run local requests from standard input")
	flag.Parse()
	password, err := os.ReadFile(os.Getenv("DB_PASSWORD_FILE"))
	if err != nil {
		log.Fatal("cannot read the database password")
	}
	cfg := mysql.NewConfig()
	cfg.Net, cfg.Addr = "tcp", os.Getenv("DB_HOST")+":3306"
	cfg.User, cfg.Passwd = os.Getenv("DB_USER"), strings.TrimSpace(string(password))
	cfg.DBName = os.Getenv("DB_NAME")
	cfg.Timeout, cfg.ReadTimeout, cfg.WriteTimeout = 3*time.Second, 3*time.Second, 3*time.Second
	connector, err := mysql.NewConnector(cfg)
	if err != nil {
		log.Fatal("invalid database configuration")
	}
	opts, err := redis.ParseURL(os.Getenv("REDIS_URL"))
	if err != nil {
		log.Fatal("invalid Redis configuration")
	}
	opts.ContextTimeoutEnabled = true
	if *trace {
		connector = sqltrace.Wrap(connector)
	}
	s := store{
		db:        sql.OpenDB(connector),
		redis:     redis.NewClient(opts),
		searchURL: strings.TrimSuffix(os.Getenv("SEARCH_URL"), "/") + "/" + cfg.DBName + "/_search",
	}
	s.db.SetMaxOpenConns(10)
	if *trace {
		defer s.db.Close()
		defer s.redis.Close()
		if err := traceRequests(s.routes(), os.Stdin, os.Stdout); err != nil {
			log.Fatal(err)
		}
		return
	}
	server := http.Server{
		Addr: ":8080", Handler: s.routes(),
		ReadTimeout: 5 * time.Second, WriteTimeout: 12 * time.Second, IdleTimeout: 30 * time.Second,
	}
	log.Fatal(server.ListenAndServe())
}

func (s *store) routes() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /health", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, 200, map[string]bool{"ok": true})
	})
	mux.HandleFunc("GET /products", s.handle(s.products, true))
	mux.HandleFunc("GET /products/{id}", s.handle(s.detail, true))
	mux.HandleFunc("PUT /favorites/{id}", s.handle(s.favorite, false))
	mux.HandleFunc("DELETE /favorites/{id}", s.handle(s.favorite, false))
	mux.HandleFunc("GET /cart", s.handle(s.cart, false))
	mux.HandleFunc("PUT /cart/items/{id}", s.handle(s.updateCart, false))
	mux.HandleFunc("DELETE /cart/items/{id}", s.handle(s.updateCart, false))
	mux.HandleFunc("GET /quote", s.handle(s.quote, false))
	mux.HandleFunc("GET /prices", s.handle(s.prices, false))
	mux.HandleFunc("PUT /prices/{id}", s.handle(s.updatePrice, false))
	return mux
}

type member struct {
	id   int
	tier string
}

type problem struct {
	status int
	code   string
}

func (e problem) Error() string { return e.code }

func positiveInt(value string, limit int) (int, bool) {
	n, err := strconv.Atoi(value)
	return n, err == nil && n > 0 && n <= limit && value == strconv.Itoa(n)
}

func jsonInt(w http.ResponseWriter, r *http.Request, field string, limit int) (int, bool) {
	mediaType, _, err := mime.ParseMediaType(r.Header.Get("Content-Type"))
	if err != nil || mediaType != "application/json" {
		return 0, false
	}
	data, err := io.ReadAll(http.MaxBytesReader(w, r.Body, 4096))
	var fields map[string]json.RawMessage
	var n int
	if err != nil || json.Unmarshal(data, &fields) != nil || json.Unmarshal(fields[field], &n) != nil {
		return 0, false
	}
	return n, n >= 1 && n <= limit
}

func (s *store) identify(r *http.Request, allowGuest bool) (member, error) {
	t := traceFor(r.Context())
	ids := r.Header.Values("X-Member-Id")
	if allowGuest && len(ids) == 0 {
		t.number("member_id", 0, false)
		return member{}, nil
	}
	id, ok := positiveInt(r.Header.Get("X-Member-Id"), 2147483647)
	t.number("member_id", id, ok && len(ids) == 1)
	if !ok || len(ids) != 1 {
		return member{}, problem{401, "member"}
	}
	m := member{id: id}
	err := s.db.QueryRowContext(r.Context(), "SELECT tier FROM members WHERE id = ?", id).Scan(&m.tier)
	if errors.Is(err, sql.ErrNoRows) {
		return member{}, problem{401, "member"}
	}
	if t != nil && err == nil {
		t.Steps["member.tier"] = m.tier
	}
	return m, err
}

type endpoint func(http.ResponseWriter, *http.Request, member) (any, error)

func (s *store) handle(fn endpoint, allowGuest bool) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		ctx, cancel := context.WithTimeout(r.Context(), 6*time.Second)
		defer cancel()
		r = r.WithContext(ctx)
		m, err := s.identify(r, allowGuest)
		var result any
		if err == nil {
			result, err = fn(w, r, m)
		}
		if err != nil {
			p, ok := err.(problem)
			if !ok {
				p = problem{503, "unavailable"}
			}
			writeJSON(w, p.status, map[string]string{"error": p.code})
			return
		}
		writeJSON(w, 200, result)
	}
}

func writeJSON(w http.ResponseWriter, status int, body any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	json.NewEncoder(w).Encode(body)
}
