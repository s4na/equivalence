// Command indexer publishes one store's small catalog after price changes.
// A single durable revision coalesces edits. Replaying the same snapshot is safe.
package main

import (
	"bytes"
	"context"
	"database/sql"
	_ "embed"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"net/http"
	"os"
	"strings"
	"time"

	"github.com/go-sql-driver/mysql"
)

//go:embed mapping.json
var mapping []byte

type indexer struct {
	db  *sql.DB
	url string
}

func main() {
	password, err := os.ReadFile(os.Getenv("DB_PASSWORD_FILE"))
	if err != nil {
		log.Fatal("cannot read database password")
	}
	cfg := mysql.NewConfig()
	cfg.Net, cfg.Addr = "tcp", os.Getenv("DB_HOST")+":3306"
	cfg.User, cfg.Passwd = os.Getenv("DB_USER"), strings.TrimSpace(string(password))
	cfg.DBName = os.Getenv("DB_NAME")
	connector, err := mysql.NewConnector(cfg)
	if err != nil {
		log.Fatal("invalid database configuration")
	}
	w := indexer{sql.OpenDB(connector), os.Getenv("SEARCH_URL") + "/" + cfg.DBName}
	// Rebuild from MySQL on startup even if only the search volume was lost.
	first := true
	for {
		ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
		err := w.sync(ctx, first)
		cancel()
		if err != nil {
			log.Print(err)
			time.Sleep(2 * time.Second)
			continue
		}
		if first {
			if err := os.WriteFile("/tmp/ready", nil, 0600); err != nil {
				log.Fatal(err)
			}
			first = false
		}
		time.Sleep(500 * time.Millisecond)
	}
}

func (w indexer) sync(ctx context.Context, first bool) error {
	tx, err := w.db.BeginTx(ctx, &sql.TxOptions{ReadOnly: true, Isolation: sql.LevelRepeatableRead})
	if err != nil {
		return err
	}
	defer tx.Rollback()
	var revision, published int64
	if err := tx.QueryRowContext(ctx, "SELECT revision, published FROM catalog_state WHERE id=1").Scan(&revision, &published); err != nil {
		return err
	}
	if !first && revision == published {
		return nil
	}
	docs, err := snapshot(ctx, tx, revision)
	if err != nil {
		return err
	}
	if err := tx.Commit(); err != nil {
		return err
	}
	if first {
		if err := w.ensureIndex(ctx); err != nil {
			return err
		}
	}
	if err := w.publish(ctx, docs); err != nil {
		return err
	}
	// Only rotate the Redis namespace after a successful, searchable bulk write.
	_, err = w.db.ExecContext(ctx, "UPDATE catalog_state SET published=? WHERE id=1 AND published < ?", revision, revision)
	return err
}

func snapshot(ctx context.Context, tx *sql.Tx, revision int64) ([]byte, error) {
	rows, err := tx.QueryContext(ctx, `
		SELECT p.id, p.name, p.category, p.price,
		       JSON_ARRAYAGG(JSON_OBJECT('size', v.size, 'ruling', v.ruling, 'stock', v.stock))
		FROM products p JOIN variants v ON v.product_id=p.id GROUP BY p.id ORDER BY p.id`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var body bytes.Buffer
	encoder := json.NewEncoder(&body)
	for rows.Next() {
		var id, price int
		var name, category string
		var variants json.RawMessage
		if err := rows.Scan(&id, &name, &category, &price, &variants); err != nil {
			return nil, err
		}
		// Do not let an older request finishing late replace newer documents.
		fmt.Fprintf(&body, `{"index":{"_id":%d,"version":%d,"version_type":"external_gte"}}`+"\n", id, revision)
		if err := encoder.Encode(map[string]any{"id": id, "name": name, "category": category, "price": price, "variants": variants}); err != nil {
			return nil, err
		}
	}
	return body.Bytes(), rows.Err()
}

func (w indexer) ensureIndex(ctx context.Context) error {
	req, err := http.NewRequestWithContext(ctx, "HEAD", w.url, nil)
	if err != nil {
		return err
	}
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		return err
	}
	resp.Body.Close()
	if resp.StatusCode == 200 {
		return nil
	}
	if resp.StatusCode != 404 {
		return fmt.Errorf("check index: %s", resp.Status)
	}
	req, err = http.NewRequestWithContext(ctx, "PUT", w.url, bytes.NewReader(mapping))
	if err != nil {
		return err
	}
	req.Header.Set("Content-Type", "application/json")
	resp, err = http.DefaultClient.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode != 200 {
		return fmt.Errorf("create index: %s", resp.Status)
	}
	return nil
}

func (w indexer) publish(ctx context.Context, docs []byte) error {
	req, err := http.NewRequestWithContext(ctx, "POST", w.url+"/_bulk?refresh=true", bytes.NewReader(docs))
	if err != nil {
		return err
	}
	req.Header.Set("Content-Type", "application/x-ndjson")
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode != 200 {
		return fmt.Errorf("bulk index: %s", resp.Status)
	}
	var result struct{ Errors *bool }
	if err := json.NewDecoder(resp.Body).Decode(&result); err != nil {
		return err
	}
	if result.Errors == nil || *result.Errors {
		return errors.New("incomplete bulk index")
	}
	return nil
}
