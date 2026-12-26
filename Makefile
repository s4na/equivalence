.PHONY: lint lint-readmes lint-code test integration services mutations lean

lint: lint-readmes lint-code

lint-code:
	ruff check src tests scripts demo/*.py demo/setup
	ruff format --check src tests scripts demo/*.py demo/setup
	bundle exec rubocop --no-server examples/ruby examples/rails tests/probes/probe.rb tests/apps/rails src/equivalence/inspect_rails.rb src/equivalence/native \
		demo/rails/app demo/rails/config demo/rails/config.ru demo/rails/Gemfile demo/rails/trace.rb demo/*mutations.rb
	output=$$(gofmt -l src/equivalence/native examples/go src/equivalence/golink tests/apps/go tests/probes demo/go) && test -z "$$output"
	go vet src/equivalence/golink/main.go
	go vet examples/go/main.go
	go vet src/equivalence/native/rewrite.go
	go vet src/equivalence/native/probe/trace.go
	cd tests/apps/go && go vet ./...
	cd src/equivalence/native/mysql && go vet ./...
	cd tests/probes && go vet ./...
	cd demo/go && go vet ./...
	actionlint

lint-readmes:
	python scripts/check_readmes.py --base "$(BASE)"

test:
	cd src/equivalence/native/mysql && go test ./...
	python -m unittest discover -s tests -v

integration:
	python -m unittest discover -s tests/integration -v

services:
	python -m unittest discover -s tests/services -v

mutations:
	python scripts/check_mutations.py rails batch races model services inventory work audit inputs publication contracts interventions reconcile

lean:
	python scripts/check_lean.py
