package sqltrace

import (
	"context"
	"database/sql"
	"database/sql/driver"
	"errors"
	"io"
	"testing"
)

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
