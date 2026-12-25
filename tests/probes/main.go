// Command counts exercises a real HTTP mux and MySQL without source annotations.
package main

import (
	"bufio"
	"context"
	"crypto/rand"
	"database/sql"
	"encoding/hex"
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

type Job struct {
	ID   string         `json:"id"`
	Kind string         `json:"kind"`
	Args map[string]int `json:"args"`
}

func activate(ctx context.Context, db *sql.DB, group int) {
	tx, err := db.BeginTx(ctx, nil)
	check(err)
	_, err = tx.ExecContext(ctx, "UPDATE visits SET active = 1 WHERE group_id = ?", group)
	check(err)
	if os.Getenv("ROLLBACK") == "1" {
		check(tx.Rollback())
	} else {
		check(tx.Commit())
	}
}

func routes(db *sql.DB, enqueue func(Job)) http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /counts/{group}", func(w http.ResponseWriter, r *http.Request) {
		ctx := r.Context()
		group, err := strconv.Atoi(r.PathValue("group"))
		if err != nil || group < 1 || group > 9 {
			w.WriteHeader(http.StatusUnprocessableEntity)
			check(json.NewEncoder(w).Encode(map[string]string{"error": "group"}))
			return
		}
		filter := "1"
		if values := r.URL.Query()["active"]; len(values) > 0 {
			filter = values[len(values)-1]
			if os.Getenv("FIRST_ACTIVE") == "1" {
				filter = values[0]
			}
		}
		if filter != "0" && filter != "1" {
			w.WriteHeader(http.StatusUnprocessableEntity)
			check(json.NewEncoder(w).Encode(map[string]string{"error": "active"}))
			return
		}
		active, err := strconv.Atoi(filter)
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
		check(db.QueryRowContext(ctx, "SELECT COUNT(*) FROM visits WHERE active = ? AND group_id = ?", active, group).Scan(&visits))
		check(db.QueryRowContext(ctx, "SELECT COUNT(*) FROM badges WHERE active = ? AND group_id = ?", active, group).Scan(&badges))
		count := visits
		if os.Getenv("WRONG_SOURCE") == "1" {
			count = badges
		}
		check(json.NewEncoder(w).Encode(map[string]int{"count": count}))
	})
	mux.HandleFunc("PUT /counts/{group}", func(w http.ResponseWriter, r *http.Request) {
		group, err := strconv.Atoi(r.PathValue("group"))
		check(err)
		activate(r.Context(), db, group)
		check(json.NewEncoder(w).Encode(map[string]bool{"saved": true}))
	})
	mux.HandleFunc("POST /counts/{group}", func(w http.ResponseWriter, r *http.Request) {
		group, err := strconv.Atoi(r.PathValue("group"))
		check(err)
		var id [12]byte
		_, err = rand.Read(id[:])
		check(err)
		enqueue(Job{hex.EncodeToString(id[:]), "activate", map[string]int{"group": group}})
		w.WriteHeader(http.StatusAccepted)
		check(json.NewEncoder(w).Encode(map[string]bool{"queued": true}))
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

	var jobs []Job
	mux := routes(db, func(j Job) { jobs = append(jobs, j) })
	input := bufio.NewScanner(os.Stdin)
	output := json.NewEncoder(os.Stdout)
	for input.Scan() {
		var spec struct {
			Method, Path, Token string
			Job                 *Job
		}
		check(json.Unmarshal(input.Bytes(), &spec))
		if job := spec.Job; job != nil {
			if job.Kind != "activate" {
				log.Fatal("unknown job")
			}
			ctx, trace := sqltrace.Capture(context.Background())
			activate(ctx, db, job.Args["group"])
			check(output.Encode(map[string]any{
				"token": spec.Token, "id": job.ID, "status": "completed",
				"sql": trace.Statements(), "jobs": []Job{},
			}))
			continue
		}
		jobs = []Job{}
		r := httptest.NewRequest(spec.Method, spec.Path, nil)
		ctx, trace := sqltrace.Capture(r.Context())
		w := httptest.NewRecorder()
		mux.ServeHTTP(w, r.WithContext(ctx))
		reply := map[string]any{
			"http": map[string]any{"status": w.Code, "body": json.RawMessage(w.Body.Bytes())},
			"sql":  trace.Statements(),
		}
		if spec.Method == "POST" {
			reply["jobs"] = jobs
		}
		check(output.Encode(reply))
	}
	check(input.Err())
}
