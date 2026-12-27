.PHONY: lint lint-readmes lint-modules report-modules lint-code test integration ruby-compat services mutations lean

lint: lint-readmes lint-modules lint-code

lint-modules:
	python -B -E -S -m scripts.module_checks --base "$${BASE:-origin/main}"

report-modules:
	python -B -E -S -m scripts.module_checks $${FOCUS:+--focus "$$FOCUS"}

lint-code:
	ruff check src tests scripts demo/*.py demo/setup
	ruff format --check src tests scripts demo/*.py demo/setup
	bundle exec rubocop --no-server examples/ruby examples/rails tests/probes/probe.rb tests/apps/rails tests/compat tests/queues tests/delivery gemfiles/*.gemfile src/equivalence/inspect_rails.rb src/equivalence/native \
		demo/rails/app demo/rails/config demo/rails/config.ru demo/rails/Gemfile demo/rails/trace.rb demo/*mutations.rb
	output=$$(gofmt -l src/equivalence/native examples/go src/equivalence/golink tests/apps/go tests/probes tests/delivery demo/go) && test -z "$$output"
	go vet tests/delivery/driver.go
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

RUBY_SERIES ?= $(shell ruby -e 'puts RUBY_VERSION.split(".").first(2).join(".")')

ruby-compat:
	ruby --disable-gems tests/compat/prism.rb
	@set -eu; unset BUNDLE_LOCKFILE; export BUNDLE_FROZEN=true; \
	for rails in 8.0 8.1; do \
		export BUNDLE_GEMFILE="$$PWD/gemfiles/rails_$$(echo "$$rails" | tr . _).gemfile"; \
		bundle install; \
		bundle exec ruby tests/compat/rails.rb "$(RUBY_SERIES)" "$$rails"; \
		bundle exec ruby tests/compat/notifications.rb; \
	done; \
	bundle exec python tests/compat/launch.py

services:
	python -m unittest discover -s tests/services -v

mutations:
	python scripts/check_mutations.py

lean:
	python scripts/check_lean.py
