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

func newJob(kind string, group int) Job {
	var id [12]byte
	_, err := rand.Read(id[:])
	check(err)
	return Job{hex.EncodeToString(id[:]), kind, map[string]int{"group": group}}
}

func activate(ctx context.Context, db *sql.DB, group int, publish func()) {
	tx, err := db.BeginTx(ctx, nil)
	check(err)
	statement := "UPDATE visits SET active = 1 WHERE group_id = ?"
	if os.Getenv("WRONG_VALUE") == "1" {
		statement = "UPDATE visits SET active = 0 WHERE group_id = ?"
	} else if os.Getenv("SINGLETON_IN") == "1" {
		statement = "UPDATE visits SET active = 1 WHERE group_id IN (?)"
	}
	_, err = tx.ExecContext(ctx, statement, group)
	check(err)
	early := os.Getenv("EARLY_ENQUEUE") == "1"
	if publish != nil && early {
		publish()
	}
	if os.Getenv("ROLLBACK") == "1" {
		check(tx.Rollback())
	} else {
		check(tx.Commit())
	}
	if publish != nil && !early {
		publish()
	}
}

func checkpoint(input *bufio.Scanner, output *json.Encoder, token, id string) string {
	check(output.Encode(map[string]string{"token": token, "id": id, "checkpoint": "read"}))
	if !input.Scan() {
		log.Fatal("missing resume")
	}
	var ack map[string]string
	check(json.Unmarshal(input.Bytes(), &ack))
	if len(ack) != 3 || ack["token"] == "" || ack["token"] == token || ack["id"] != id || ack["resume"] != "read" {
		log.Fatal("unexpected resume")
	}
	return ack["token"]
}

func increment(ctx context.Context, db *sql.DB, id int, afterRead func()) {
	var total int
	check(db.QueryRowContext(ctx, "SELECT total FROM counters WHERE id = ?", id).Scan(&total))
	afterRead()
	if os.Getenv("STALE_WRITE") == "1" {
		// Both workers overwrite the same value if their reads overlapped.
		_, err := db.ExecContext(ctx, "UPDATE counters SET total = ? WHERE id = ?", total+1, id)
		check(err)
		return
	}
	_, err := db.ExecContext(ctx, "UPDATE counters SET total = total + 1 WHERE id = ?", id)
	check(err)
}

const pageSize = 3

func pending(ctx context.Context, db *sql.DB, group, cursor int) []int {
	rows, err := db.QueryContext(ctx, "SELECT id FROM deliveries WHERE group_id=? AND active=0 AND id>? ORDER BY id LIMIT ?", group, cursor, pageSize)
	check(err)
	defer rows.Close()
	var ids []int
	for rows.Next() {
		var id int
		check(rows.Scan(&id))
		ids = append(ids, id)
	}
	check(rows.Err())
	return ids
}

func activatePending(ctx context.Context, db *sql.DB, group, stop int) ([][]int, string) {
	pages := [][]int{}
	cursor, count := 0, 0
	for {
		ids := pending(ctx, db, group, cursor)
		if len(ids) == 0 || (os.Getenv("DROP_PARTIAL_PAGE") == "1" && len(ids) < pageSize) {
			return pages, "completed"
		}
		for i, id := range ids {
			_, err := db.ExecContext(ctx, "UPDATE deliveries SET active=1, confirmed=1 WHERE id=?", id)
			check(err)
			cursor = id
			count++
			if count == stop {
				return append(pages, ids[:i+1]), "failed"
			}
		}
		pages = append(pages, ids)
	}
}

func crashBeforeCommit(ctx context.Context, db *sql.DB, group int, pages [][]int, token, jobID string) {
	ids := pending(ctx, db, group, 0)
	if len(ids) == 0 {
		log.Fatal("missing pending row")
	}
	tx, err := db.BeginTx(ctx, nil)
	check(err)
	defer tx.Rollback()
	if os.Getenv("NO_PENDING_WRITE") != "1" {
		_, err = tx.ExecContext(ctx, "UPDATE deliveries SET active=1, confirmed=1 WHERE id=?", ids[0])
		check(err)
	}
	check(json.NewEncoder(os.Stdout).Encode(map[string]any{
		"token": token, "id": jobID, "pid": os.Getpid(), "checkpoint": "before_commit",
		"pages": pages, "pending": ids[0],
	}))
	_, _ = os.Stdin.Read(make([]byte, 1))
	log.Fatal("expected a forced stop")
}

func routes(db *sql.DB, enqueue func(Job)) http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("PUT /visibility", func(w http.ResponseWriter, r *http.Request) {
		values, present := r.URL.Query()["visible"]
		if present {
			var bind any
			switch values[len(values)-1] {
			case "":
				bind = nil
			case "off":
				bind = 0
			case "on":
				bind = 1
			default:
				panic("unsupported fixture value")
			}
			_, err := db.ExecContext(r.Context(), "UPDATE flags SET visible = ? WHERE id = 1", bind)
			check(err)
		}
		check(json.NewEncoder(w).Encode(map[string]bool{"saved": present}))
	})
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
		if os.Getenv("OFFSET_COUNT") == "1" {
			count++
		}
		check(json.NewEncoder(w).Encode(map[string]int{"count": count}))
	})
	mux.HandleFunc("PUT /counts/{group}", func(w http.ResponseWriter, r *http.Request) {
		group, err := strconv.Atoi(r.PathValue("group"))
		check(err)
		activate(r.Context(), db, group, nil)
		check(json.NewEncoder(w).Encode(map[string]bool{"saved": true}))
	})
	mux.HandleFunc("POST /counts/{group}", func(w http.ResponseWriter, r *http.Request) {
		group, err := strconv.Atoi(r.PathValue("group"))
		check(err)
		if group < 1 || group > 9 {
			if os.Getenv("ENQUEUE_ON_REJECTION") == "1" {
				enqueue(newJob("count-active", group))
			}
			w.WriteHeader(http.StatusUnprocessableEntity)
			check(json.NewEncoder(w).Encode(map[string]string{"error": "group"}))
			return
		}
		enqueue(newJob("activate", group))
		w.WriteHeader(http.StatusAccepted)
		check(json.NewEncoder(w).Encode(map[string]bool{"queued": true}))
	})
	return mux
}

func main() {
	password, err := os.ReadFile(os.Getenv("DB_PASSWORD_FILE"))
	check(err)
	cfg := mysql.NewConfig()
	port := os.Getenv("DB_PORT")
	if port == "" {
		port = "3306"
	}
	cfg.Net, cfg.Addr = "tcp", os.Getenv("DB_HOST")+":"+port
	cfg.User, cfg.Passwd = os.Getenv("DB_USER"), strings.TrimSpace(string(password))
	cfg.DBName = os.Getenv("DB_NAME")
	connector, err := mysql.NewConnector(cfg)
	check(err)
	db := sql.OpenDB(sqltrace.Wrap(connector))
	defer db.Close()

	input := bufio.NewScanner(os.Stdin)
	output := json.NewEncoder(os.Stdout)
	for input.Scan() {
		var spec struct {
			Method, Path, Token string
			Job                 *Job
			StopAfter           int  `json:"stop_after"`
			Crash               bool `json:"crash"`
		}
		check(json.Unmarshal(input.Bytes(), &spec))
		ctx, trace := sqltrace.Capture(context.Background())
		jobs := []Job{}
		enqueue := func(j Job) {
			jobs = append(jobs, j)
			trace.Enqueue(j.ID)
		}
		if job := spec.Job; job != nil {
			group := job.Args["group"]
			reply := map[string]any{
				"token": spec.Token, "id": job.ID, "status": "completed",
			}
			switch job.Kind {
			case "activate-pending":
				pages, status := activatePending(ctx, db, group, spec.StopAfter)
				if spec.Crash && status == "failed" {
					crashBeforeCommit(ctx, db, group, pages, spec.Token, job.ID)
				}
				reply["result"] = map[string]any{"pages": pages}
				reply["status"] = status
			case "increment":
				increment(ctx, db, job.Args["id"], func() {
					reply["token"] = checkpoint(input, output, spec.Token, job.ID)
				})
				reply["result"] = job.Args["id"]
			case "activate":
				activate(ctx, db, group, func() {
					if os.Getenv("SKIP_CHECK") == "1" {
						return
					}
					enqueue(newJob("count-active", group))
					if os.Getenv("DOUBLE_ENQUEUE") == "1" {
						enqueue(newJob("count-active", group))
					}
				})
			case "count-active":
				var count int
				check(db.QueryRowContext(ctx, "SELECT COUNT(*) FROM visits WHERE active = 1 AND group_id = ?", group).Scan(&count))
				reply["result"] = count
			default:
				log.Fatal("unknown job")
			}
			reply["sql"] = trace.Statements()
			reply["jobs"] = jobs
			reply["enqueues"] = trace.Enqueues()
			check(output.Encode(reply))
			continue
		}
		r := httptest.NewRequest(spec.Method, spec.Path, nil)
		w := httptest.NewRecorder()
		routes(db, enqueue).ServeHTTP(w, r.WithContext(ctx))
		reply := map[string]any{
			"http":     map[string]any{"status": w.Code, "body": json.RawMessage(w.Body.Bytes())},
			"sql":      trace.Statements(),
			"enqueues": trace.Enqueues(),
		}
		if spec.Method == "POST" {
			reply["jobs"] = jobs
		}
		check(output.Encode(reply))
	}
	check(input.Err())
}
