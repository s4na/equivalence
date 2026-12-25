package main

import (
	"context"
	"database/sql/driver"
	"errors"
)

// Only the local trace process wraps the connector. Keep the optional driver
// interfaces used by database/sql, including transactions and cancellation.
type traceConnector struct{ driver.Connector }

type mysqlConnection interface {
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

type traceConn struct{ mysqlConnection }

func (c traceConnector) Connect(ctx context.Context) (driver.Conn, error) {
	conn, err := c.Connector.Connect(ctx)
	if err != nil {
		return nil, err
	}
	mysql, ok := conn.(mysqlConnection)
	if !ok {
		conn.Close()
		return nil, errors.New("unsupported connection for tracing")
	}
	return traceConn{mysql}, nil
}

// Capture once at dispatch. When the driver returns ErrSkip, database/sql
// retries the same query and arguments as a prepared statement.
func (c traceConn) QueryContext(ctx context.Context, query string, args []driver.NamedValue) (driver.Rows, error) {
	recordSQL(ctx, query, args)
	return c.mysqlConnection.QueryContext(ctx, query, args)
}

func (c traceConn) ExecContext(ctx context.Context, query string, args []driver.NamedValue) (driver.Result, error) {
	recordSQL(ctx, query, args)
	return c.mysqlConnection.ExecContext(ctx, query, args)
}

type statement struct {
	SQL  string `json:"sql"`
	Args []any  `json:"args"`
}

func recordSQL(ctx context.Context, query string, args []driver.NamedValue) {
	if t := traceFor(ctx); t != nil {
		values := make([]any, len(args))
		for i, arg := range args {
			values[i] = arg.Value
		}
		t.SQL = append(t.SQL, statement{query, values})
	}
}
