.PHONY: lint test integration services

lint:
	ruff check src tests
	ruff format --check src tests
	bundle exec rubocop --no-server examples/ruby tests/apps/rails src/equivalence/inspect_rails.rb src/equivalence/native
	output=$$(gofmt -l src/equivalence/native examples/go src/equivalence/golink tests/apps/go) && test -z "$$output"
	go vet src/equivalence/golink/main.go
	go vet examples/go/main.go
	go vet src/equivalence/native/rewrite.go
	go vet src/equivalence/native/probe/trace.go
	cd tests/apps/go && go vet ./...
	actionlint

test:
	python -m unittest discover -s tests -v

integration:
	python -m unittest discover -s tests/integration -v

services:
	python -m unittest discover -s tests/services -v
