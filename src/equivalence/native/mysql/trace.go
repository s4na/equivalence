// Package sqltrace records synchronous database/sql calls in a test request.
// Open the database with Wrap and pass the context from Capture to every call.
package sqltrace

import (
	"context"
	"database/sql/driver"
	"errors"
	"io"
	"math"
	"net"
	"net/netip"
	"os"
	"reflect"
	"strconv"
	"sync"
	"time"
	"unicode/utf8"
)

// Statement contains the actual converted driver arguments. Failed calls
// invalidate the evidence without exposing potentially sensitive error text.
type Statement struct {
	SQL   string `json:"sql"`
	Args  []any  `json:"args"`
	Error bool   `json:"error,omitempty"`
}

type logKey struct{}

type Log struct {
	mu         sync.Mutex
	statements []Statement
}

func Capture(ctx context.Context) (context.Context, *Log) {
	l := new(Log)
	return context.WithValue(ctx, logKey{}, l), l
}

func (l *Log) Statements() []Statement {
	l.mu.Lock()
	defer l.mu.Unlock()
	return append([]Statement{}, l.statements...)
}

func (l *Log) record(query string, args []driver.NamedValue, failed bool) int {
	if l == nil {
		return -1
	}
	event := Statement{SQL: query, Args: make([]any, len(args)), Error: failed || !utf8.ValidString(query)}
	for i, arg := range args {
		if supported(arg.Value) {
			event.Args[i] = arg.Value
		} else {
			event.Error = true
		}
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	index := len(l.statements)
	if !markStatement(index) {
		event.Error = true
	}
	l.statements = append(l.statements, event)
	return index
}

// Only the position crosses the wire. Wait for its acknowledgement so the
// next synchronous service request cannot overtake the SQL notification.
func markStatement(index int) bool {
	endpoint, enabled := os.LookupEnv("EQUIV_SQL_EVENTS")
	if !enabled {
		return true
	}
	addr, err := netip.ParseAddrPort(endpoint)
	if err != nil || addr.Addr().String() != "127.0.0.1" || addr.Port() == 0 {
		return false
	}
	const limit = 2 * time.Second
	c, err := net.DialTimeout("tcp4", addr.String(), limit)
	if err != nil {
		return false
	}
	defer c.Close()
	if c.SetDeadline(time.Now().Add(limit)) != nil {
		return false
	}
	if _, err := io.WriteString(c, "SQL "+strconv.Itoa(index)+"\n"); err != nil {
		return false
	}
	var ack [3]byte
	_, err = io.ReadFull(c, ack[:])
	return err == nil && string(ack[:]) == "OK\n"
}

// Binary and temporal binds would silently become strings in JSON.
func supported(value any) bool {
	switch v := value.(type) {
	case nil, int64, uint64, bool:
		return true
	case string:
		return utf8.ValidString(v)
	case float64:
		return !math.IsNaN(v) && !math.IsInf(v, 0)
	}
	return false
}

// Wrap preserves the optional driver interfaces used by go-sql-driver/mysql.
func Wrap(c driver.Connector) driver.Connector { return connector{c} }

type connector struct{ driver.Connector }

type mysqlConn interface {
	driver.Conn
	driver.ConnBeginTx
	driver.ConnPrepareContext
	driver.ExecerContext
	driver.QueryerContext
	driver.NamedValueChecker
	driver.Pinger
	driver.SessionResetter
	driver.Validator
}

type conn struct {
	mysqlConn
	transaction *Log
}

// A connection can fail before a statement reaches the driver. An empty
// error marker distinguishes that failure from a request that used no SQL.
func connectionResult(ctx context.Context, err error) error {
	if err != nil {
		log, _ := ctx.Value(logKey{}).(*Log)
		log.record("", nil, true)
	}
	return err
}

func (c connector) Connect(ctx context.Context) (driver.Conn, error) {
	raw, err := c.Connector.Connect(ctx)
	if err != nil {
		return nil, connectionResult(ctx, err)
	}
	mysql, ok := raw.(mysqlConn)
	if !ok {
		raw.Close()
		return nil, connectionResult(ctx, errors.New("unsupported connection for MySQL tracing"))
	}
	return &conn{mysqlConn: mysql}, nil
}

func (c *conn) Ping(ctx context.Context) error {
	return connectionResult(ctx, c.mysqlConn.Ping(ctx))
}

func (c *conn) ResetSession(ctx context.Context) error {
	return connectionResult(ctx, c.mysqlConn.ResetSession(ctx))
}

// database/sql serializes driver calls on one connection. Keep the BeginTx
// owner for tx.Exec, tx.Query and commit/rollback, which omit the context.
func (c *conn) log(ctx context.Context) *Log {
	if c.transaction != nil {
		return c.transaction
	}
	l, _ := ctx.Value(logKey{}).(*Log)
	return l
}

func (c *conn) BeginTx(ctx context.Context, opts driver.TxOptions) (driver.Tx, error) {
	raw, err := c.mysqlConn.BeginTx(ctx, opts)
	l := c.log(ctx)
	// Non-default transaction modes require additional session state.
	l.record("BEGIN", nil, err != nil || opts.ReadOnly || opts.Isolation != 0)
	if err != nil {
		return nil, err
	}
	c.transaction = l
	return &tx{Tx: raw, conn: c}, nil
}

type tx struct {
	driver.Tx
	conn *conn
}

func (t *tx) finish(sql string, err error) error {
	t.conn.transaction.record(sql, nil, err != nil)
	t.conn.transaction = nil
	return err
}

func (t *tx) Commit() error   { return t.finish("COMMIT", t.Tx.Commit()) }
func (t *tx) Rollback() error { return t.finish("ROLLBACK", t.Tx.Rollback()) }

// A successful QueryContext only opens the result stream. Keep its original
// position in the log even if other statements run before Next or Close.
type tracedRows struct {
	driver.Rows
	log   *Log
	index int
}

// Both text and binary rows in go-sql-driver/mysql expose this metadata.
type columnMetadata interface {
	ColumnTypeDatabaseTypeName(int) string
	ColumnTypeNullable(int) (bool, bool)
	ColumnTypePrecisionScale(int) (int64, int64, bool)
	ColumnTypeScanType(int) reflect.Type
}

func (l *Log) query(query string, args []driver.NamedValue, rows driver.Rows, err error) (driver.Rows, error) {
	if l == nil {
		return rows, err
	}
	index := l.record(query, args, err != nil || rows == nil)
	if err != nil || rows == nil {
		return rows, err
	}
	traced := &tracedRows{Rows: rows, log: l, index: index}
	if metadata, ok := rows.(columnMetadata); ok {
		return struct {
			*tracedRows
			columnMetadata
		}{traced, metadata}, nil
	}
	return traced, nil
}

func (r *tracedRows) check(err error) error {
	if err != nil {
		r.log.mu.Lock()
		r.log.statements[r.index].Error = true
		r.log.mu.Unlock()
	}
	return err
}

func (r *tracedRows) Close() error {
	return r.check(r.Rows.Close())
}

func (r *tracedRows) Next(dest []driver.Value) error {
	err := r.Rows.Next(dest)
	if err == io.EOF {
		return err
	}
	return r.check(err)
}

func (r *tracedRows) HasNextResultSet() bool {
	sets, ok := r.Rows.(driver.RowsNextResultSet)
	return ok && sets.HasNextResultSet()
}

func (r *tracedRows) NextResultSet() error {
	sets, ok := r.Rows.(driver.RowsNextResultSet)
	if !ok {
		return io.EOF
	}
	err := sets.NextResultSet()
	if err == io.EOF {
		return err
	}
	return r.check(err)
}

// ErrSkip requests a prepared execution. Record that execution once, below.
func (c *conn) QueryContext(ctx context.Context, query string, args []driver.NamedValue) (driver.Rows, error) {
	rows, err := c.mysqlConn.QueryContext(ctx, query, args)
	if err == driver.ErrSkip {
		return rows, err
	}
	return c.log(ctx).query(query, args, rows, err)
}

func (c *conn) ExecContext(ctx context.Context, query string, args []driver.NamedValue) (driver.Result, error) {
	result, err := c.mysqlConn.ExecContext(ctx, query, args)
	if err != driver.ErrSkip {
		c.log(ctx).record(query, args, err != nil)
	}
	return result, err
}

type mysqlStmt interface {
	driver.Stmt
	driver.StmtExecContext
	driver.StmtQueryContext
	driver.NamedValueChecker
}

type stmt struct {
	mysqlStmt
	conn  *conn
	query string
}

func (c *conn) PrepareContext(ctx context.Context, query string) (driver.Stmt, error) {
	raw, err := c.mysqlConn.PrepareContext(ctx, query)
	if err != nil {
		c.log(ctx).record(query, nil, true)
		return nil, err
	}
	prepared, ok := raw.(mysqlStmt)
	if !ok {
		raw.Close()
		c.log(ctx).record(query, nil, true)
		return nil, errors.New("unsupported statement for MySQL tracing")
	}
	return &stmt{prepared, c, query}, nil
}

func (s *stmt) QueryContext(ctx context.Context, args []driver.NamedValue) (driver.Rows, error) {
	rows, err := s.mysqlStmt.QueryContext(ctx, args)
	return s.conn.log(ctx).query(s.query, args, rows, err)
}

func (s *stmt) ExecContext(ctx context.Context, args []driver.NamedValue) (driver.Result, error) {
	result, err := s.mysqlStmt.ExecContext(ctx, args)
	s.conn.log(ctx).record(s.query, args, err != nil)
	return result, err
}
