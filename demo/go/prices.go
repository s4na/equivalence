package main

import (
	"database/sql"
	"errors"
	"net/http"
)

// The editor is a synthetic member reserved for the local comparison.
const editorID = 5

func (s *store) prices(_ http.ResponseWriter, r *http.Request, m member) (any, error) {
	if m.id != editorID {
		return nil, problem{403, "editor"}
	}
	var revision, published int64
	err := s.db.QueryRowContext(r.Context(), "SELECT revision, published FROM catalog_state WHERE id=1").Scan(&revision, &published)
	return map[string]int64{"revision": revision, "published": published}, err
}

func (s *store) updatePrice(w http.ResponseWriter, r *http.Request, m member) (any, error) {
	if m.id != editorID {
		return nil, problem{403, "editor"}
	}
	id, ok := positiveInt(r.PathValue("id"), 2147483647)
	if !ok {
		return nil, problem{404, "product"}
	}
	price, valid := jsonInt(w, r, "price", 100000)
	ctx := r.Context()
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return nil, err
	}
	defer tx.Rollback()

	// Serializing editors makes a repeated price update a no-op. The indexer
	// observes the new revision and price together only after commit.
	var revision int64
	if err := tx.QueryRowContext(ctx, "SELECT revision FROM catalog_state WHERE id=1 FOR UPDATE").Scan(&revision); err != nil {
		return nil, err
	}
	var current int
	err = tx.QueryRowContext(ctx, "SELECT price FROM products WHERE id=?", id).Scan(&current)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, problem{404, "product"}
	}
	if err != nil {
		return nil, err
	}
	if !valid {
		return nil, problem{422, "price"}
	}
	if price != current {
		if _, err := tx.ExecContext(ctx, "UPDATE products SET price=? WHERE id=?", price, id); err != nil {
			return nil, err
		}
		revision++
		if _, err := tx.ExecContext(ctx, "UPDATE catalog_state SET revision=? WHERE id=1", revision); err != nil {
			return nil, err
		}
	}
	if err := tx.Commit(); err != nil {
		return nil, err
	}
	return map[string]any{"id": id, "price": price, "revision": revision}, nil
}
