// Command counts exercises a real HTTP mux and MySQL without source annotations.
package main

import (
	"bufio"
	"database/sql"
	"encoding/json"
	"log"
	"net/http"
	"net/http/httptest"
	"os"
	"strconv"
	"strings"

	"example.invalid/sqltrace"
	"github.com/go-sql-driver/mysql"
)

func check(err error) {
	if err != nil {
		log.Fatal(err)
	}
}

func routes(db *sql.DB) http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /counts/{group}", func(w http.ResponseWriter, r *http.Request) {
		ctx := r.Context()
		group, err := strconv.Atoi(r.PathValue("group"))
		check(err)
		if os.Getenv("EXTRA_LOCK") == "1" {
			tx, err := db.BeginTx(ctx, nil)
			check(err)
			rows, err := tx.QueryContext(ctx, "SELECT id FROM visits WHERE group_id = ? FOR UPDATE", group)
			check(err)
			check(rows.Close())
			check(tx.Commit())
		}
		// Reverse the Rails predicate order, including the bound group ID.
		var visits, badges int
		check(db.QueryRowContext(ctx, "SELECT COUNT(*) FROM visits WHERE active = 1 AND group_id = ?", group).Scan(&visits))
		check(db.QueryRowContext(ctx, "SELECT COUNT(*) FROM badges WHERE active = 1 AND group_id = ?", group).Scan(&badges))
		count := visits
		if os.Getenv("WRONG_SOURCE") == "1" {
			count = badges
		}
		check(json.NewEncoder(w).Encode(map[string]int{"count": count}))
	})
	mux.HandleFunc("PUT /counts/{group}", func(w http.ResponseWriter, r *http.Request) {
		group, err := strconv.Atoi(r.PathValue("group"))
		check(err)
		tx, err := db.BeginTx(r.Context(), nil)
		check(err)
		_, err = tx.ExecContext(r.Context(), "UPDATE visits SET active = 1 WHERE group_id = ?", group)
		check(err)
		if os.Getenv("ROLLBACK") == "1" {
			check(tx.Rollback())
		} else {
			check(tx.Commit())
		}
		check(json.NewEncoder(w).Encode(map[string]bool{"saved": true}))
	})
	return mux
}

func main() {
	password, err := os.ReadFile(os.Getenv("DB_PASSWORD_FILE"))
	check(err)
	cfg := mysql.NewConfig()
	cfg.Net, cfg.Addr = "tcp", os.Getenv("DB_HOST")+":3306"
	cfg.User, cfg.Passwd = os.Getenv("DB_USER"), strings.TrimSpace(string(password))
	cfg.DBName = os.Getenv("DB_NAME")
	connector, err := mysql.NewConnector(cfg)
	check(err)
	db := sql.OpenDB(sqltrace.Wrap(connector))
	defer db.Close()

	mux := routes(db)
	input := bufio.NewScanner(os.Stdin)
	output := json.NewEncoder(os.Stdout)
	for input.Scan() {
		var spec struct{ Method, Path string }
		check(json.Unmarshal(input.Bytes(), &spec))
		r := httptest.NewRequest(spec.Method, spec.Path, nil)
		ctx, trace := sqltrace.Capture(r.Context())
		w := httptest.NewRecorder()
		mux.ServeHTTP(w, r.WithContext(ctx))
		check(output.Encode(map[string]any{
			"http": map[string]any{"status": w.Code, "body": json.RawMessage(w.Body.Bytes())},
			"sql":  trace.Statements(),
		}))
	}
	check(input.Err())
}
