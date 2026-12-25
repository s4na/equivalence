package application

type Storage interface {
	Call(string, any, any, ...string)
}

func Catalog(store Storage, color string) []string {
	key := "catalog:" + color
	var titles []string
	store.Call("cache", []string{"GET", key}, &titles, "application")
	if titles != nil {
		return finish(store, titles, "cache")
	}
	query := map[string]any{
		"query": map[string]any{"term": map[string]string{"color": color}},
		"sort":  []map[string]string{{"rank": "asc"}}, "size": 10,
	}
	var ids []int
	store.Call("search", query, &ids, "application", "cache")
	titles = make([]string, 0, len(ids))
	source := "search"
	for _, id := range ids {
		title := lookup(store, id)
		if title != nil {
			titles = append(titles, *title)
		}
		source = "mysql"
	}
	var saved bool
	store.Call("cache", []any{"SETEX", key, 90, titles}, &saved, "application", source)
	return finish(store, titles, source)
}

func finish(store Storage, titles []string, source string) []string {
	var ack bool
	store.Call("application", map[string][]string{"titles": titles}, &ack, source)
	return titles
}

func lookup(store Storage, id int) *string {
	var title *string
	store.Call("mysql", []any{"SELECT title FROM inventory WHERE id = %s AND enabled = 1", id}, &title, "search")
	return title
}
