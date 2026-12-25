package main

import (
	"context"
	"net/http"
)

type item struct {
	ID       int `json:"id"`
	Quantity int `json:"quantity"`
	Price    int `json:"unit_price"`
	Total    int `json:"line_total"`
}

type cart struct {
	Items    []item `json:"items"`
	Subtotal int    `json:"subtotal"`
}

func (s *store) loadCart(ctx context.Context, memberID int) (cart, error) {
	rows, err := s.db.QueryContext(ctx, `
		SELECT c.product_id, c.quantity, p.price
		FROM cart_items c JOIN products p ON p.id=c.product_id
		WHERE c.member_id=? ORDER BY c.product_id`, memberID)
	if err != nil {
		return cart{}, err
	}
	defer rows.Close()
	out := cart{Items: []item{}}
	for rows.Next() {
		var line item
		if err := rows.Scan(&line.ID, &line.Quantity, &line.Price); err != nil {
			return cart{}, err
		}
		line.Total = line.Price * line.Quantity
		out.Subtotal += line.Total
		out.Items = append(out.Items, line)
	}
	return out, rows.Err()
}

func (s *store) cart(_ http.ResponseWriter, r *http.Request, m member) (any, error) {
	return s.loadCart(r.Context(), m.id)
}

func (s *store) updateCart(w http.ResponseWriter, r *http.Request, m member) (any, error) {
	id, available, err := s.stock(r)
	if err != nil {
		return nil, err
	}
	if r.Method == http.MethodPut {
		n, ok := jsonInt(w, r, "quantity", 99)
		if !ok {
			return nil, problem{422, "quantity"}
		}
		if n > available {
			return nil, problem{409, "stock"}
		}
		_, err = s.db.ExecContext(r.Context(), `
			INSERT INTO cart_items (member_id, product_id, quantity) VALUES (?,?,?)
			ON DUPLICATE KEY UPDATE quantity=?`, m.id, id, n, n)
	} else {
		_, err = s.db.ExecContext(r.Context(), "DELETE FROM cart_items WHERE member_id=? AND product_id=?", m.id, id)
	}
	if err != nil {
		return nil, err
	}
	return s.loadCart(r.Context(), m.id)
}

type quote struct {
	Subtotal       int `json:"subtotal"`
	MemberDiscount int `json:"member_discount"`
	CouponDiscount int `json:"coupon_discount"`
	Tax            int `json:"tax"`
	Shipping       int `json:"shipping"`
	Total          int `json:"total"`
}

// Each discount rounds down to whole yen before the next one is applied.
func (c cart) price(tier, coupon string) quote {
	out := quote{Subtotal: c.Subtotal}
	net := c.Subtotal
	if tier == "gold" {
		out.MemberDiscount = net * 5 / 100
		net -= out.MemberDiscount
	}
	if coupon == "SAVE10" {
		out.CouponDiscount = min(net/10, 500)
		net -= out.CouponDiscount
	}
	out.Tax = net / 10
	if len(c.Items) > 0 && net < 5000 {
		out.Shipping = 500
	}
	out.Total = net + out.Tax + out.Shipping
	return out
}

func (s *store) quote(_ http.ResponseWriter, r *http.Request, m member) (any, error) {
	coupon := param(r.URL.Query(), "coupon", "")
	if coupon != "" && coupon != "SAVE10" {
		return nil, problem{422, "coupon"}
	}
	c, err := s.loadCart(r.Context(), m.id)
	if err != nil {
		return nil, err
	}
	return c.price(m.tier, coupon), nil
}
