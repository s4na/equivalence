module example.invalid/counts

go 1.26.0

replace example.invalid/sqltrace => ../../src/equivalence/native/mysql

require (
	example.invalid/sqltrace v0.0.0
	github.com/go-sql-driver/mysql v1.11.0
)

require filippo.io/edwards25519 v1.2.0 // indirect
