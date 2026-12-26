# Follow a request through both applications

**English** · [日本語](follow.ja.md) · [Guides](README.md) · [Overview](../README.md)

- [Exercise raw query inputs](#exercise-raw-query-inputs)
- [Read the evidence](#read-the-evidence)
- [Trace search results into a rendered response](#trace-search-results-into-a-rendered-response)
- [Distinguish Redis calls from cache events](#distinguish-redis-calls-from-cache-events)

Check the [Rails callbacks and notifications](rails.md) in the execution
details. A gap there can leave the overall result `unknown` even when the
HTTP responses match. An observed HTTP difference still counts.

`equiv follow` ships its own probes. Supply two checkouts and one or more
GET paths. No graph files, server processes or function mapping are needed
as inputs. Install each application's test dependencies first. For the
synthetic pair, install the repository bundle and use a recent Go toolchain
(CI uses Go 1.26 and Ruby 4.0 for this example).

```sh
bundle install
bundle exec equiv follow --left tests/apps/rails --right tests/apps/go \
  --endpoint '/quotes/:units' --endpoint '/availability/{size}' \
  --value 3 --value 0 --out reports/trial
```

Open `reports/trial/index.html`. In this example both apps return the same
JSON, including the 422 error for zero units on the quote route. The raw
bytes can differ by a trailing newline. Different parameter names and
helper calls still appear as structural differences.

```mermaid
flowchart TD
  A[Concrete GET cases] --> B[Rails test environment]
  A --> C[Go test overlay]
  B --> D[Rack dispatch + TracePoint + notifications]
  C --> E[Go parser + compiler + httptest]
  D --> F[Executed Rails graph]
  E --> G[Executed Go graph]
  F --> H[Compare HTTP, dependencies and operations]
  G --> H
  H --> I[HTML + JSON]
```

**Use trusted test environments only.** This command executes application
code, including initializers and test setup. It inherits your environment.
Use disposable test databases and isolated service endpoints. A GET can
write data or call external services. Cases share a process per side.
Probes use temporary files in the checkouts. Keep reports and diagnostics
private. They can contain source, query strings, SQL literals and paths.

- Repeat `--endpoint` for concrete paths (including encoded queries) or
  templates. Each `--value` fills all placeholders in a path with the same
  value. The default is 1. At most 32 distinct cases run in selection order.
- Rails boots `config/environment.rb` in test mode. Select a
  [compatible Ruby](development.md#ruby-and-rails-compatibility) on your PATH.
  If the app has a Gemfile, the default launcher and `compare --verify-rails`
  use it and ignore `BUNDLE_GEMFILE` and `BUNDLE_LOCKFILE` paths outside the app.
  You can select a different bundle inside the app with absolute paths.
  A custom launcher such as `--rails-command 'bundle exec ruby'` keeps the
  caller's bundle settings, as do apps without a Gemfile. To run in
  an existing fixture context use `--rails-example spec/requests/items_spec.rb:15`.
  This selects an RSpec example and runs the requests in a prepended after
  hook. The launcher then defaults to `bundle exec rspec`.
- Go requires a local Go parser and a module. The runner looks for a package
  with a test file containing both TestMain and a package-level
  `var mux = http.NewServeMux()`, or a main function starting with consecutive
  single-line `http.HandleFunc` registrations. Only this registration prefix
  is replayed for main. Select a package with `--go-package cmd/server`.
  Use `--go-tags integration` for build tags. A custom `--go-command` must
  accept Go subcommands and see the same module files, including the overlay.
  Arbitrary routers, middleware setup and build configurations may need
  a test mux. Launcher arguments are split without a shell.

## Exercise raw query inputs

Add `--probe-query n` to a GET whose query does not already contain `n`.
Each path expands to 13 requests including omission, blank, reordered and
identical duplicates, malformed digits and signed integer boundaries. The
32-case cap still applies. The [integration test](../tests/integration/test_raw_query.py)
compares the default Go getter with a handler selecting the last value.

Read `http_result` and `http_counts` separately from graph differences.
An HTTP match covers status, Location and body for one run. It does not
extend the static proof over common decimal inputs. `query.reads` compares
the observed values for that key at Rails parameter lookups and supported
Go query getters. Missing, unsupported or conflicting readings are unknown.
Rails parameter maps can also include path and nested fields.

`execution[].observations` lists reads and conversions (`to_i`, `ParseInt`,
`Atoi`, `ParseBool`) separately. Strings use SHA-256 digests. Equal values
do not establish provenance. `calls` shows entered application methods and
Ruby raises, including callbacks that ran on the request thread. Child
jobs and other threads need separate evidence.

## Read the evidence

Use the Rails [dynamic target check](rails.md#identify-dynamic-targets) to see
which methods or constants the inputs reached and which sites still need a test.

`rails.json` and `go.json` store executed nodes, locations and edges.
`report.json` gives paths as node indices. Follow `execution[].paths` in
the corresponding graph. The application layer counts entered functions,
control records service order, and dependencies follow definitions, observed
arguments, results and members. Temporal and inferred links alone never
establish data dependencies. A service terminates one path and starts another.

The probes recognize Active Record SQL, cache events, selected search client
calls and Go call conventions for SQL, search and cache clients. The MySQL
label groups SQL calls regardless of driver. A cache event need not reach
Redis. Argument fingerprints cover selected values, not every wire field.
They can differ across language encodings. Aliasing, equal scalar values,
callbacks, short circuits, concurrent work, dynamic dispatch and template
reads can omit or overstate dependencies. A read inside a rendered fragment
does not prove it changed the bytes. Check `limits` and the node trail.
An unseen operation is not proof of absence.

`http_changes` compares status, Location and body (parsed JSON with sorted
keys when possible, otherwise bytes). `wire_equal` compares body bytes.
Other headers and browser rendering are outside this command. Exit 1 means
a detected difference, which can be structural only. Exit 2 means unknown
or a runner error. A matching run cannot prove equivalence for all inputs.
Use identical seeds, repeat an unchanged run and inspect the changed layer
before attributing a delta to a code change.

## Trace search results into a rendered response

`execution[].chains` displays a witness with node indices and short labels.
The `chains` layer compares the observed paths on each side. Open the
corresponding side's graph to inspect all contributing edges.

```mermaid
flowchart LR
    S[Search call] -->|same search object| Q[Load hits via SQL]
    Q --> R[Loaded records]
    R -->|same instance| H[Returned search member]
    H --> A[Read attribute]
    A --> T[Rendered fragment]
    T -->|present in body| B[HTTP response]
    Q -.-> P[Association preload]
```

On Rails, the probe observes Sunspot execution, lazy hit loading through
Active Record, and the actual collection returned by `results`. Nested
relations have independent SQL scopes. A relation must have a single
observed SQL statement and a matching returned record for that SQL link.
On Go, the probe follows executed assignments, arguments and results.
Both sides join the two path segments at the same SQL node. A search and an
unrelated database read in the same request are insufficient. A path
shows observed data use, not the exact bytes contributed by each field.

## Distinguish Redis calls from cache events

`cache` includes framework notifications. `redis` records supported Ruby
client calls and Go client call sites identified by naming conventions.
The key fingerprint includes the operation. Ruby GET and HGET also report
hit or miss in `redis_outcomes`. These are client observations. Pipelines,
retries, client wrappers, errors and other protocols can require separate
server-side verification. An empty layer does not establish a cache hit or
a cache miss.

For reproducible comparisons, populate isolated test stores from the same
fixture, check sorted row digests over the same columns, rebuild both search
indexes and start with empty cache namespaces. Keep request order fixed
when measuring a warm cache. Compare service counters before and after the
run. Then change a single displayed value, check both bodies and repeat
after restoring the fixture. The tool does not reset your stores.
