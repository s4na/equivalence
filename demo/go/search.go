package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"slices"
	"strings"
	"time"

	"github.com/redis/go-redis/v9"
)

type searchParams struct {
	Query, Category    string
	Page, PerPage      int
	Sort, Size, Ruling string
	InStock            bool
}

type results struct {
	IDs   []int
	Total int
}

// Rails uses the last occurrence of a repeated scalar parameter.
func param(values url.Values, key, fallback string) string {
	if v := values[key]; len(v) > 0 {
		return v[len(v)-1]
	}
	return fallback
}

func parseSearch(v url.Values) (searchParams, error) {
	page, validPage := positiveInt(param(v, "page", "1"), 100)
	perPage, validSize := positiveInt(param(v, "per_page", "3"), 20)
	if !validPage || !validSize {
		return searchParams{}, problem{422, "pagination"}
	}
	read := func(key string) string { return strings.TrimSpace(param(v, key, "")) }
	stock := read("in_stock")
	p := searchParams{
		Query: read("q"), Category: read("category"),
		Page: page, PerPage: perPage, Sort: read("sort"),
		Size: read("size"), Ruling: read("ruling"), InStock: stock == "1",
	}
	if p.Sort == "" {
		p.Sort = "id"
	}
	if !slices.Contains([]string{"id", "price_asc", "price_desc"}, p.Sort) ||
		!slices.Contains([]string{"", "A5", "B5"}, p.Size) ||
		!slices.Contains([]string{"", "grid", "plain"}, p.Ruling) ||
		!slices.Contains([]string{"", "1", "0"}, stock) {
		return searchParams{}, problem{422, "filters"}
	}
	return p, nil
}

func (s *store) products(w http.ResponseWriter, r *http.Request, m member) (any, error) {
	params, err := parseSearch(r.URL.Query())
	if err != nil {
		return nil, err
	}
	t := traceFor(r.Context())
	if t != nil {
		t.Params["q"], t.Params["category"] = params.Query, params.Category
		t.Params["size"], t.Params["ruling"] = params.Size, params.Ruling
		t.Params["sort"], t.Params["in_stock"] = params.Sort, params.InStock
		t.Params["page"], t.Params["per_page"] = params.Page, params.PerPage
	}
	hits, status, err := s.lookup(r.Context(), params)
	if err != nil {
		return nil, err
	}
	if t != nil {
		t.Steps["catalog"] = map[string]any{"ids": hits.IDs, "total": hits.Total}
	}
	items, err := s.hydrate(r.Context(), m.id, hits.IDs)
	if err != nil {
		return nil, err
	}
	if len(items) != len(hits.IDs) {
		return nil, errors.New("search index and catalog disagree")
	}
	if t != nil {
		t.Steps["products"] = items
	}
	w.Header().Set("X-Cache", status)
	return map[string]any{
		"items":    from(t, "items", items, "catalog.ids", "products"),
		"total":    from(t, "total", hits.Total, "catalog.total"),
		"page":     from(t, "page", params.Page, "page"),
		"per_page": from(t, "per_page", params.PerPage, "per_page"),
	}, nil
}

// Cache only ordered IDs and the total. Favorites always come from MySQL.
func (s *store) lookup(ctx context.Context, p searchParams) (results, string, error) {
	var published int64
	if err := s.db.QueryRowContext(ctx, "SELECT published FROM catalog_state WHERE id=1").Scan(&published); err != nil {
		return results{}, "", err
	}
	input, err := json.Marshal(p)
	if err != nil {
		return results{}, "", err
	}
	key := fmt.Sprintf("search:%d:%x", published, sha256.Sum256(input))
	t := traceFor(ctx)
	if t != nil {
		key = t.prefix + key
	}
	raw, err := s.redis.Get(ctx, key).Bytes()
	if t != nil && (err == nil || errors.Is(err, redis.Nil)) {
		outcome := "MISS"
		if err == nil {
			outcome = "HIT"
		}
		t.Steps["redis"] = map[string]any{"published": published, "outcome": outcome}
	}
	if err == nil {
		var hits results
		err = json.Unmarshal(raw, &hits)
		return hits, "HIT", err
	}
	if !errors.Is(err, redis.Nil) {
		return results{}, "", err
	}
	hits, err := s.search(ctx, p)
	if err != nil {
		return results{}, "", err
	}
	data, err := json.Marshal(hits)
	if err != nil {
		return results{}, "", err
	}
	const ttl = time.Minute
	if t != nil {
		t.Steps["redis.ttl"] = ttl.Seconds()
	}
	return hits, "MISS", s.redis.Set(ctx, key, data, ttl).Err()
}

type clause map[string]any

func term(field, value string) clause {
	return clause{"term": clause{field: value}}
}

func (p searchParams) query() clause {
	clauses := clause{}
	if p.Query != "" {
		clauses["must"] = clause{"match": clause{
			"name": map[string]string{"query": p.Query, "operator": "and"},
		}}
	}
	var filters, variants []clause
	if p.Category != "" {
		filters = append(filters, term("category", p.Category))
	}
	if p.Size != "" {
		variants = append(variants, term("variants.size", p.Size))
	}
	if p.Ruling != "" {
		variants = append(variants, term("variants.ruling", p.Ruling))
	}
	if p.InStock {
		variants = append(variants, clause{"range": clause{"variants.stock": clause{"gt": 0}}})
	}
	// A single nested bool requires one variant to meet every option.
	if len(variants) > 0 {
		filters = append(filters, clause{"nested": clause{
			"path": "variants", "query": clause{"bool": clause{"filter": variants}},
		}})
	}
	if len(filters) > 0 {
		clauses["filter"] = filters
	}
	return clause{"bool": clauses}
}

func (s *store) search(ctx context.Context, p searchParams) (results, error) {
	order := []clause{}
	if direction, ok := strings.CutPrefix(p.Sort, "price_"); ok {
		order = append(order, clause{"price": direction})
	}
	order = append(order, clause{"id": "asc"})
	body, err := json.Marshal(clause{
		"query": p.query(),
		"from":  (p.Page - 1) * p.PerPage, "size": p.PerPage,
		"sort": order, "track_total_hits": true,
		"_source": []string{"id"},
	})
	if err != nil {
		return results{}, err
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, s.searchURL, bytes.NewReader(body))
	if err != nil {
		return results{}, err
	}
	req.Header.Set("Content-Type", "application/json")
	t := traceFor(ctx)
	if t != nil {
		t.Steps["search.query"] = json.RawMessage(body)
	}
	response, err := http.DefaultClient.Do(req)
	if err != nil {
		return results{}, err
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusOK {
		return results{}, fmt.Errorf("search returned %d", response.StatusCode)
	}
	var page struct {
		Timeout bool                 `json:"timed_out"`
		Shards  struct{ Failed int } `json:"_shards"`
		Hits    struct {
			Total struct{ Value int }
			Hits  []struct {
				Source struct{ ID int } `json:"_source"`
			}
		}
	}
	if err := json.NewDecoder(io.LimitReader(response.Body, 1<<20)).Decode(&page); err != nil {
		return results{}, err
	}
	if page.Timeout || page.Shards.Failed != 0 || page.Hits.Hits == nil {
		return results{}, errors.New("incomplete search")
	}
	out := results{Total: page.Hits.Total.Value, IDs: make([]int, len(page.Hits.Hits))}
	for i, hit := range page.Hits.Hits {
		out.IDs[i] = hit.Source.ID
	}
	if t != nil {
		t.Steps["search.result"] = map[string]any{"ids": out.IDs, "total": out.Total}
	}
	return out, nil
}
