package main

import (
	"context"
	"database/sql"
	"errors"
	"net/http"
	"strconv"
	"strings"
)

type variant struct {
	Size   string `json:"size"`
	Ruling string `json:"ruling"`
	Stock  int    `json:"stock"`
}

type product struct {
	ID          int       `json:"id"`
	Name        string    `json:"name"`
	Category    string    `json:"category"`
	Price       int       `json:"price"`
	Stock       int       `json:"stock"`
	Favorite    bool      `json:"favorite"`
	Brand       string    `json:"brand"`
	Engraving   bool      `json:"engraving"`
	ReviewCount int       `json:"review_count"`
	Variants    []variant `json:"variants"`
}

// Fetch every variant for the matched products, including ones outside the
// search filters. Count reviews before the join to avoid counting them per variant.
func (s *store) hydrate(ctx context.Context, memberID int, ids []int) ([]product, error) {
	t := traceFor(ctx)
	items := make([]product, 0, len(ids))
	if len(ids) == 0 {
		return items, nil
	}
	args := []any{memberID}
	for _, id := range ids {
		args = append(args, id)
	}
	rows, err := s.db.QueryContext(ctx, `
		SELECT p.id, p.name, p.category, p.price, p.stock, f.product_id IS NOT NULL,
		       b.name, COALESCE(p.engraving, b.engraving), COALESCE(r.total, 0),
		       v.size, v.ruling, v.stock, p.brand_id, p.engraving IS NULL
		FROM products p
		JOIN brands b ON b.id=p.brand_id
		JOIN variants v ON v.product_id=p.id
		LEFT JOIN favorites f ON f.product_id=p.id AND f.member_id=?
		LEFT JOIN (SELECT product_id, COUNT(*) AS total FROM reviews GROUP BY product_id) r
		       ON r.product_id=p.id
		WHERE p.id IN (?`+strings.Repeat(",?", len(ids)-1)+`) ORDER BY v.id`, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	byID := make(map[int]product, len(ids))
	var brands map[int]int
	if t != nil {
		brands = make(map[int]int)
	}
	for rows.Next() {
		var p product
		var v variant
		var brandID int
		var inherited bool
		if err := rows.Scan(&p.ID, &p.Name, &p.Category, &p.Price, &p.Stock, &p.Favorite,
			&p.Brand, &p.Engraving, &p.ReviewCount, &v.Size, &v.Ruling, &v.Stock,
			&brandID, &inherited); err != nil {
			return nil, err
		}
		if t != nil {
			brands[p.ID] = brandID
			source := "products.engraving"
			if inherited {
				source = "brands.engraving"
			}
			t.Links["product."+strconv.Itoa(p.ID)+".engraving"] = []string{source}
		}
		p.Variants = append(byID[p.ID].Variants, v)
		byID[p.ID] = p
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}
	if t != nil && len(byID) > 0 {
		t.Steps["brands"] = brands
		for _, key := range []string{"id", "name", "category", "price", "stock"} {
			t.Links["product."+key] = []string{"products." + key}
		}
		t.Links["product.brand"] = []string{"brands.name"}
		t.Links["product.review_count"] = []string{"reviews.product_id"}
		t.Links["product.variants"] = []string{"variants.product_id", "variants.size", "variants.ruling", "variants.stock"}
		t.Links["product.favorite"] = []string{"guest"}
		if memberID != 0 {
			t.Links["product.favorite"] = []string{"favorites.member_id", "favorites.product_id"}
		}
	}
	// SQL orders variants within a card. The index determines the card order.
	for _, id := range ids {
		if p, ok := byID[id]; ok {
			items = append(items, p)
		}
	}
	return items, nil
}

type review struct {
	Rating int    `json:"rating"`
	Body   string `json:"body"`
}

type details struct {
	product
	Reviews []review `json:"reviews"`
	Related []int    `json:"related_ids"`
}

func (s *store) detail(_ http.ResponseWriter, r *http.Request, m member) (any, error) {
	id, ok := positiveInt(r.PathValue("id"), 2147483647)
	if !ok {
		return nil, problem{404, "product"}
	}
	ctx := r.Context()
	t := traceFor(ctx)
	t.number("id", id, true)
	items, err := s.hydrate(ctx, m.id, []int{id})
	if err != nil {
		return nil, err
	}
	if len(items) == 0 {
		return nil, problem{404, "product"}
	}
	if t != nil {
		t.Steps["products"] = items
	}
	out := details{product: items[0], Reviews: []review{}, Related: []int{}}
	reviews, err := s.db.QueryContext(ctx, "SELECT rating, body FROM reviews WHERE product_id=? ORDER BY id", id)
	if err != nil {
		return nil, err
	}
	defer reviews.Close()
	for reviews.Next() {
		var v review
		if err := reviews.Scan(&v.Rating, &v.Body); err != nil {
			return nil, err
		}
		out.Reviews = append(out.Reviews, v)
	}
	if err := reviews.Err(); err != nil {
		return nil, err
	}
	related, err := s.db.QueryContext(ctx, "SELECT id FROM products WHERE category=? AND id<>? ORDER BY id LIMIT 2", out.Category, id)
	if err != nil {
		return nil, err
	}
	defer related.Close()
	for related.Next() {
		var other int
		if err := related.Scan(&other); err != nil {
			return nil, err
		}
		out.Related = append(out.Related, other)
	}
	out.Reviews = from(t, "reviews", out.Reviews, "reviews.rating", "reviews.body")
	out.Related = from(t, "related_ids", out.Related, "products.category", "products.id")
	return out, related.Err()
}

func (s *store) stock(r *http.Request) (int, int, error) {
	id, ok := positiveInt(r.PathValue("id"), 2147483647)
	if !ok {
		return 0, 0, problem{404, "product"}
	}
	traceFor(r.Context()).number("id", id, true)
	var available int
	err := s.db.QueryRowContext(r.Context(), "SELECT stock FROM products WHERE id=?", id).Scan(&available)
	if errors.Is(err, sql.ErrNoRows) {
		err = problem{404, "product"}
	}
	return id, available, err
}

func (s *store) favorite(_ http.ResponseWriter, r *http.Request, m member) (any, error) {
	id, _, err := s.stock(r)
	if err != nil {
		return nil, err
	}
	add := r.Method == http.MethodPut
	if add {
		_, err = s.db.ExecContext(r.Context(), `
			INSERT INTO favorites (member_id, product_id) VALUES (?,?)
			ON DUPLICATE KEY UPDATE member_id=?`, m.id, id, m.id)
	} else {
		_, err = s.db.ExecContext(r.Context(), "DELETE FROM favorites WHERE member_id=? AND product_id=?", m.id, id)
	}
	return map[string]any{"id": id, "favorite": from(traceFor(r.Context()), "favorite", add, "method", "member_id", "id")}, err
}
