package sqltrace

import (
	"context"
	"database/sql"
	"database/sql/driver"
	"errors"
	"io"
	"net"
	"slices"
	"testing"
	"time"
)

func TestPublicationOrder(t *testing.T) {
	_, log := Capture(context.Background())
	if got := log.Enqueues(); got == nil || len(got) != 0 {
		t.Fatalf("expected complete empty evidence: %#v", got)
	}
	log.Enqueue("root")
	log.record("BEGIN", nil, false)
	log.record("UPDATE items SET units = ?", []driver.NamedValue{{Value: int64(3)}}, false)
	log.Enqueue("early")
	log.record("COMMIT", nil, false)
	log.Enqueue("first")
	log.Enqueue("second")
	want := []Publication{{"root", 0}, {"early", 2}, {"first", 3}, {"second", 3}}
	if got := log.Enqueues(); !slices.Equal(got, want) {
		t.Fatalf("unexpected positions: %#v", got)
	}
}

func TestIncompletePublicationOrder(t *testing.T) {
	for _, test := range []struct {
		name  string
		apply func(*Log)
	}{
		{"worker publication", func(l *Log) { l.Enqueue("new") }},
		{"worker SQL", func(l *Log) { l.record("COMMIT", nil, false) }},
	} {
		t.Run(test.name, func(t *testing.T) {
			_, log := Capture(context.Background())
			done := make(chan struct{})
			go func() {
				test.apply(log)
				close(done)
			}()
			<-done
			log.Enqueue("late")
			if log.Enqueues() != nil {
				t.Fatal("foreign work must invalidate order")
			}
		})
	}
	_, log := Capture(context.Background())
	for range 1025 {
		log.Enqueue("job")
	}
	if log.Enqueues() != nil {
		t.Fatal("overflow must invalidate order")
	}
}

type testRows struct {
	next, advance, close error
}

func (testRows) Columns() []string           { return []string{"n"} }
func (r testRows) Next([]driver.Value) error { return r.next }
func (r testRows) Close() error              { return r.close }
func (testRows) HasNextResultSet() bool      { return true }
func (r testRows) NextResultSet() error      { return r.advance }

type testConn struct {
	mysqlConn
	rows driver.Rows
}

func (c testConn) QueryContext(context.Context, string, []driver.NamedValue) (driver.Rows, error) {
	return c.rows, nil
}

type testStmt struct {
	mysqlStmt
	rows driver.Rows
}

func (s testStmt) QueryContext(context.Context, []driver.NamedValue) (driver.Rows, error) {
	return s.rows, nil
}

func TestQueryRows(t *testing.T) {
	failure := errors.New("driver error")
	for _, path := range []string{"direct", "prepared"} {
		for name, raw := range map[string]testRows{
			"EOF":           {io.EOF, io.EOF, nil},
			"Next":          {failure, nil, nil},
			"NextResultSet": {io.EOF, failure, nil},
			"Close":         {io.EOF, io.EOF, failure},
		} {
			t.Run(path+"/"+name, func(t *testing.T) {
				ctx, log := Capture(context.Background())
				c := &conn{mysqlConn: testConn{rows: raw}}
				var rows driver.Rows
				var err error
				if path == "prepared" {
					s := &stmt{mysqlStmt: testStmt{rows: raw}, conn: c, query: "SELECT 1"}
					rows, err = s.QueryContext(ctx, nil)
				} else {
					rows, err = c.QueryContext(ctx, "SELECT 1", nil)
				}
				if err != nil {
					t.Fatal(err)
				}

				// Another query can finish before the first result is consumed.
				log.record("SELECT 2", nil, false)

				if err := rows.Next(nil); err != raw.next {
					t.Fatalf("Next returned %v, want %v", err, raw.next)
				}
				if raw.next == io.EOF {
					sets, ok := rows.(driver.RowsNextResultSet)
					if !ok || !sets.HasNextResultSet() {
						t.Fatal("lost multiple result sets")
					}
					if err := sets.NextResultSet(); err != raw.advance {
						t.Fatalf("NextResultSet returned %v, want %v", err, raw.advance)
					}
				}
				if err := rows.Close(); err != raw.close {
					t.Fatalf("Close returned %v, want %v", err, raw.close)
				}
				got := log.Statements()
				failed := raw.next == failure || raw.advance == failure || raw.close == failure
				if len(got) != 2 || got[0].SQL != "SELECT 1" || got[0].Error != failed ||
					got[1].SQL != "SELECT 2" || got[1].Error {
					t.Fatalf("unexpected statements: %+v", got)
				}
			})
		}
	}
}

type failingConnector struct {
	driver.Connector
	err error
}

func (c failingConnector) Connect(context.Context) (driver.Conn, error) {
	return nil, c.err
}

func TestConnectionFailure(t *testing.T) {
	failure := errors.New("connection failed")
	db := sql.OpenDB(Wrap(failingConnector{err: failure}))
	defer db.Close()
	ctx, log := Capture(context.Background())
	if _, err := db.QueryContext(ctx, "SELECT 1"); err != failure {
		t.Fatalf("QueryContext returned %v, want connection failure", err)
	}
	got := log.Statements()
	if len(got) != 1 || !got[0].Error || got[0].SQL != "" {
		t.Fatalf("expected one failed observation without SQL: %+v", got)
	}
}

type sessionConn struct {
	mysqlConn
	err error
}

func (c sessionConn) Ping(context.Context) error         { return c.err }
func (c sessionConn) ResetSession(context.Context) error { return c.err }

func TestSessionErrors(t *testing.T) {
	ctx, log := Capture(context.Background())
	c := &conn{mysqlConn: sessionConn{}}
	if c.Ping(ctx) != nil || c.ResetSession(ctx) != nil || len(log.Statements()) != 0 {
		t.Fatal("successful connection checks should not add SQL")
	}
	c.mysqlConn = sessionConn{err: driver.ErrBadConn}
	if c.Ping(ctx) != driver.ErrBadConn || c.ResetSession(ctx) != driver.ErrBadConn {
		t.Fatal("connection errors must reach database/sql")
	}
	got := log.Statements()
	if len(got) != 2 || !got[0].Error || !got[1].Error {
		t.Fatalf("expected both connection failures to be recorded: %+v", got)
	}
}

func TestSQLPositionsRequireAcknowledgement(t *testing.T) {
	listener, err := net.ListenTCP("tcp4", &net.TCPAddr{IP: net.IPv4(127, 0, 0, 1)})
	if err != nil {
		t.Fatal(err)
	}
	defer listener.Close()
	t.Setenv("EQUIV_SQL_EVENTS", listener.Addr().String())
	done := make(chan []Statement, 1)
	go func() {
		_, log := Capture(context.Background())
		for _, query := range []string{"BEGIN", "COMMIT", "BEGIN", "ROLLBACK"} {
			log.record(query, nil, false)
		}
		done <- log.Statements()
	}()

	for i, want := range []string{"SQL 0\n", "SQL 1\n", "SQL 2\n", "SQL 3\n"} {
		listener.SetDeadline(time.Now().Add(3 * time.Second))
		conn, err := listener.AcceptTCP()
		if err != nil {
			t.Fatal(err)
		}
		conn.SetDeadline(time.Now().Add(3 * time.Second))
		var line [6]byte
		if _, err := io.ReadFull(conn, line[:]); err != nil || string(line[:]) != want {
			conn.Close()
			t.Fatalf("expected %q, got %q (%v)", want, line, err)
		}
		if i != 3 {
			_, err = io.WriteString(conn, "OK\n")
		}
		conn.Close()
		if err != nil {
			t.Fatal(err)
		}
	}
	got := <-done
	if len(got) != 4 || got[0].Error || got[1].Error || got[2].Error || !got[3].Error {
		t.Fatalf("expected only the final marker to fail, got %+v", got)
	}
}
