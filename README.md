# Equivalence

**English** · [日本語](README.ja.md)

Compare how two implementations of an HTTP endpoint compute a response. Equivalence
is a Python library and a local CLI. It reads a subset of Rails and Go source,
follows helper calls and asks Z3 whether a shared input can produce different
status codes or JSON values. An optional replay step sends generated GET requests
to local test servers.

| What would you like to check? | Start here |
| --- | --- |
| How an input affects OpenSearch, MySQL and JSON | [Run the store demo](#run-the-rails-and-go-store-demo) · [Inspect request flows](demo/README.md#compare-request-flows) |
| Which rows were saved or locked, and which fields depend on them | [Record MySQL effects](#record-mysql-effects) |
| Whether two calculations can disagree | [Try the examples](#try-the-synthetic-examples) · [Check the supported subset](#what-the-result-covers) |
| Which code handled a request | [Follow a request](#follow-a-request-through-both-applications) · [Read the evidence](#read-the-evidence) |
| How to compare recorded results | [HTTP and screenshots](#offline-traces-and-screenshots) · [Endpoint graphs](#compare-complete-endpoint-graphs) |
| How to contribute | [Development and tests](#development) |

See [PLAN.md](PLAN.md) for implementation status, design decisions and the scope of the accuracy tests (in Japanese).

## Run the Rails and Go store demo

From the repository root, start both apps with MySQL, Redis and OpenSearch.

```sh
docker compose up --build --wait
```

Open [the store](http://127.0.0.1:8080/) and select **A5**, **Grid** and
**In stock**. Only Grid Notebook matches all three conditions. Add it to
the cart and apply `SAVE10`. Choose **Inspect** to compare both responses.
The [demo guide](demo/README.md) also shows how to check search ranking
after price edits and detect a rolled-back write behind matching responses.
To compare the request parameters, actual OpenSearch queries, MySQL
reads and writes, and how each app builds the response, install the Python
package using the [setup commands](#try-the-synthetic-examples) and run the [request flow check](demo/README.md#compare-request-flows).
It uses the synthetic stores and temporarily changes a price.

```sh
python demo/check_flow.py --out reports/flows --mutations
equiv flows --left reports/flows/rails.json --right reports/flows/go.json
```

Open `reports/flows/index.html` locally to see which fields changed when
each input varied. Run `docker compose stop` when finished.

## Try the synthetic examples

Use Python 3.11 or newer. Run these commands from the repository root.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
equiv compare --left examples/ruby --right examples/go \
  --endpoint 'GET /scale/:n' --endpoint 'GET /step/:n' \
  --json reports/example.json --html reports/example.html
```

The example intentionally exits with code 1. The source snippets are fixtures
for static analysis. No Rails or Go installation is needed for this command.

| Endpoint | Expected result | Why |
| --- | --- | --- |
| `GET /scale/:n` | equivalent | The helper computes `3*n + 6` and the other implementation uses `(n+2)*3`. The input is restricted to signed 32-bit values and the Go result uses 64 bits. |
| `GET /step/:n` | different | At `n = 5`, one response has `active: true` and the other has `active: false`. |

You can also use `--endpoint '/scale/:n,/step/:n'`. GET is the default.
Omit the option to compare the union of discovered route patterns. Static
segments and HTTP methods must match. A parameter such as `:n` or `{value}`
matches by segment position. The report calls the second segment `path2`.

### Library

```python
from equivalence import compare

report = compare("examples/ruby", "examples/go", ["/step/:n"])
assert report["endpoints"][0]["witness"] == {"path2": 5}
```

The returned object can be encoded as JSON. Treat it as private when analyzing
your own code. It may contain route templates, function names, input keys and
generated values. Output files are created only on request. Choose a fresh
destination on each run.

## What the result covers

```mermaid
flowchart LR
  R[Rails routes and actions] --> G[Inputs, calls and guarded responses]
  A[Go registrations and handlers] --> G
  G --> D[Shared input domain]
  D --> S{Can the modeled responses differ?}
  S -->|Yes| W[Witness]
  S -->|No| E[Equivalent in this domain]
  S -->|Inconclusive| U[Unknown]
  W --> P[Optional local GET replay]
  D --> P
```

The static command parses files with Tree-sitter. It never imports, builds or
starts the inspected application. It expects valid source and conventional
framework bindings. The model is deliberately narrow.

- **Discovery** uses a Rails root with `config/routes.rb` or a Go directory.
  It recognizes literal Rails routes like `get "/step/:n", to: "numbers#step"`
  and Go `http.HandleFunc("GET /step/{n}", step)` registrations with named
  handlers. Source placeholders must use Rails `:name` or Go `{name}` syntax.
  Rails registrations must be direct children of a top-level
  `Rails.application.routes.draw` block.
  Only consecutive registrations at the start of Go's `main` in package
  `main` are considered active. Other recognized calls yield `unknown`.
  Analyze a single executable per root. Dynamic registrations, resource macros, nested routers, build tags
  and middleware are outside discovery. Undiscovered routes can be absent
  from both sides. Request important routes explicitly. Overlapping discovered
  patterns for the same verb yield `unknown` even when the other pattern was
  omitted from the command.
- **Inputs** are canonical decimal integers. The tool links Rails
  `params[:n].to_i` with Go `PathValue` or `URL.Query().Get` parsed with
  `strconv.Atoi` or decimal `strconv.ParseInt`. It assumes successful parsing
  and intersects the accepted integer ranges. The report shows these bounds.
  Ruby integers are unbounded. Go `int` is modeled as 64-bit. Invalid,
  missing, repeated and out-of-range inputs are outside this model.
- **Computation** covers simple local bindings, pure positional helpers in
  a controller, top-level Ruby singleton methods or local Go packages, conditionals, Boolean logic, signed arithmetic,
  division and remainder by nonzero constants, and comparisons. Go arithmetic
  wraps at the modeled width. Ruby and Go round negative quotients differently.
  The adapters assume standard operators and imports. They do not resolve
  runtime overrides, callbacks, reflection or arbitrary language semantics.
- **Outputs** are modeled status codes and flat JSON objects from
  `render json:` and `json.NewEncoder(w).Encode(...)`. Go maps must have string keys and a built-in signed integer, Boolean or string
  value type. The static comparison ignores wire formatting, headers, external state, timing and side effects.
  A proof applies only to the translated expressions under these assumptions.
- **Limits** include 512 expansion steps, 24 response paths per endpoint
  and a 2.5 second solver budget per comparison. Missing or ambiguous routes,
  unsupported handler statements and inconclusive queries yield `unknown`.
  Check the evidence before relying on a result.

## From a route to a response

The runnable test applications implement the same two endpoints with different
directory layouts. Only functions reached from each selected handler contribute
to its guarded response expressions.

```mermaid
flowchart TD
  R["config/routes.rb"] --> C["app/controllers · QuotesController#show"]
  C --> M["app/models · Parcel.allowed? and Parcel.cost"]
  G["cmd/server · http.HandleFunc"] --> T["internal/transport · Quote"]
  T --> A["internal/application · CanShip and Amount"]
  A --> D["internal/domain · Accepts and Price"]
  M --> X["Compare status and JSON for each feasible pair of paths"]
  D --> X
```

For a Go module, install Go 1.23 or newer. Equivalence runs its own packaged
Go program outside the target tree. It sends a source snapshot to Go's parser
and `go/types` to resolve named functions across packages, including aliased
imports. The checker uses the standard library and the local module only.
External dependencies, interface dispatch and build-specific file selection
are outside the model. Without a module, the simpler file-based adapter
assumes conventional bindings in one directory.

Both endpoints are equivalent for canonical signed 32-bit decimal inputs.
The integration suite also demonstrates the limit of this result. For
`/quotes/2x`, Ruby's `to_i` reads the leading integer and Rails returns 200.
Go rejects the trailing character and returns 422. A runtime trace comparison
detects this difference outside the solver's domain.

### Verify Rails bindings

```sh
bundle exec equiv compare --left tests/apps/rails --right tests/apps/go \
  --endpoint /quotes/:units --endpoint /availability/:units --verify-rails
```

Use `--verify-rails` only with trusted, disposable apps. After static analysis
it **executes** each relevant Rails app's `config/environment.rb` in test mode.
Initializers may access external resources. With an app Gemfile it uses
`bundle exec ruby`. The Python API takes `verify_rails=True`.

For each conclusive route, the check looks up the registered verb, template
and action, then compares Ruby's loaded method locations with the source
definitions used by the model. A missing binding, changed location, action
callback or failed boot downgrades the result to `unknown`. The JSON field
`rails_verified` lists verified sides. This checks bindings at boot. It does
not prove arbitrary metaprogramming, route precedence or request-time dispatch.

## Optional runtime checks

### Local HTTP

```sh
equiv compare --left examples/ruby --right examples/go \
  --endpoint /step/:n --ports 8081 8082
```

Use only disposable test servers you control. GET handlers can change state.
The two ports refer to already running servers on IPv4 loopback, in left/right
order. The fixtures do not start servers. The CLI sends up to 32 cases per
route to each server, prioritizing a witness and then varying one input at a
time. It does not follow redirects. It compares status, selected headers
(Content-Type, Location and Cache-Control) and exact body bytes. Missing inputs,
transport failures and bodies over 2 MB yield unknown observations. The report
stores verdicts rather than response bodies.

### Offline traces and screenshots

```sh
equiv traces --left reports/left.json --right reports/right.json
python -m pip install '.[visual]'
equiv pixels --left reports/left.png --right reports/right.png
```

For traces, supply two JSON objects with the same case keys. Each value is
a map from layer name to a normalized observation. For example,

```json
{
  "case-1": {
    "http": {"status": 200},
    "mysql": ["read"],
    "redis": [],
    "search": {"hits": 2},
    "dom": ["output"],
    "visual": "frame-A",
    "actions": ["submit"]
  }
}
```

The trace command compares supplied values per layer. Array order matters.
An absent or null observation is unknown when its layer is requested by either
side. An empty array is an observed empty sequence. Use your own instrumentation
to capture and normalize data. The tool does not connect to databases or
collect browser events. The pixels command compares decoded RGBA values and
reports a changed pixel count for equally sized still images.

### Exit codes

| Code | Meaning |
| --- | --- |
| 0 | All requested checks with evidence matched |
| 1 | At least one difference, even if other checks were unknown |
| 2 | Unknown results without a difference, invalid arguments or input error |

## Development

```sh
python -m pip install -e '.[visual]' ruff==0.17.8
bundle install
go install github.com/rhysd/actionlint/cmd/actionlint@v1.7.12
make lint
make test
bundle exec make integration
```

CI uses Python 3.11, Go 1.26 and Ruby 4.0. Put the Go binary directory on
PATH for actionlint. Integration tests use Rack and Go's ServeMux in process,
without listening on a port. They check expected responses and generated
boundary cases, then alter the price, limit, error status and error body in
temporary copies. Each counterexample must reproduce on both request stacks.
They also check a Ruby runtime override and an unsupported Go side effect.

When you change a README, update its English and Japanese versions in
the same PR. GitHub Actions checks the root and `demo/` pairs separately,
including the language links and shell, Python and JSON examples.
Run `make lint-readmes BASE=origin/main` locally to check the changes
against the current main branch. Review the translations for meaning.

Use only synthetic examples in public contributions. See [AGENTS.md](AGENTS.md)
for the publication rules. The code is distributed under the [MIT License](LICENSE).

## Record MySQL effects

A successful response can hide a rolled-back update. `equiv record` checks
the rows visible from a separate MySQL connection before and after **each
request**. It also records SQL in execution order, including locks and
transaction boundaries. `equiv flows` compares two recordings offline.

To try it, install the package and start the Compose services above, then run
the [independent check](tests/probes/check.py). It creates temporary databases
and users for two small apps with their own routes, tables and handlers. The
check covers rollback, an extra lock, reordered filters and two counts that
happen to agree until one row changes.

```sh
python tests/probes/check.py
```

### Connect a test application

1. Prepare isolated copies of the same synthetic data. Use MySQL 8, InnoDB,
   primary keys, simple identifiers and at most 10,000 rows per table. The
   reader needs SELECT access to all tables. Keep other writers and schema
   changes out of the test. Let background work settle before each reply.
2. Write a trusted driver that reads one JSON request per line, runs it and
   flushes one JSON response per line on stdout. Each reply needs `http`
   with `status` and `body`, and an ordered `sql` array of `{"sql":"…","args":[]}`
   entries. Report gaps under `issues` by layer. See the [Rails driver](tests/probes/probe.rb)
   for `Equivalence::SQLTrace.capture` and the [Go driver](tests/probes/main.go)
   for `sqltrace.Wrap` and `Capture`. Run synchronously in an isolated process.
   Propagate the captured context to all Go database calls.
3. Create `cases.json`, for example `{"counts":{"method":"GET","path":"/counts/7"}}`.
   The following template uses your driver and MySQL client configuration.
   Commands run directly, without shell expansion. Keep credentials out of
   arguments and keep recordings private. Choose a new output file each time.

```sh
equiv record --requests cases.json --driver './test-driver' \
  --database 'mysql -BNr sample' \
  --variant './test-driver --fixture changed' 'mysql -BNr changed' \
  --out reports/left.json
```

Repeat for the other implementation using `reports/right.json` and separate
databases with the same starting rows and changes.

```sh
equiv flows --left reports/left.json --right reports/right.json \
  --html reports/comparison.html
```

Omit `--variant` for writes or a single fixture. For GETs, each repeatable
`--variant` pairs a second driver with a copy that differs by **one cell or
one row's presence**. Both driver and reader must point to that copy.
The recorder repeats each request twice per fixture. The `sources` layer
reports which JSON pointers responded to the change, along with the actual
response, SQL and ordered events. It needs no field annotations. It tests
only the changes you supplied. Keep caches isolated and deterministic.

The [SQL parser](src/equivalence/sql.py) binds arguments and normalizes table
aliases and supported pure `AND` predicates. It preserves projections,
ordering, limits and statement order. Different query strategies may yield
a SQL difference even when HTTP and saved rows match. The [store adapter](demo/store_sql.py)
adds its own rules for joins and preloads. `state` measures net row changes
in one database. `order` reflects observed statements, including locks
without writes. Different initial rows, mismatched trials and incomplete
evidence yield `unknown`. Invalid inputs or failed collection exit with code 2.

## Follow a request through both applications

`equiv follow` ships its own probes. Supply two checkouts and one or more
GET paths. No graph files, server processes or function mapping are needed
as inputs. Install each application's test dependencies first. For the
synthetic pair, install the repository bundle and use a recent Go toolchain
(CI uses Go 1.26 and Ruby 4).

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
- Rails boots `config/environment.rb` in test mode. Use
  `--rails-command 'bundle exec ruby'` to change the launcher. To run in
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

### Read the evidence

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

### Trace search results into a rendered response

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

### Distinguish Redis calls from cache events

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

## Compare complete endpoint graphs

Use `graphs` for external effects. The arithmetic solver in `compare` does
not reason about database contents. The graph command accepts two compiler
exports or two sets of recorded requests. It never boots the applications.
Keep the exports and reports private. They can contain source, queries,
input values and paths.

```sh
equiv graphs --left reports/a.json --right reports/b.json \
  --endpoint 'GET /catalog/:color' --html reports/delta.html --json reports/delta.json
equiv graphs --observed --left reports/run-a.json --right reports/run-b.json
```

Repeat `--endpoint` to select exact graph keys. By default the union is
checked. Use the same route template on both sides. A missing graph is unknown.

### Compiler exports

A frontend supplies a JSON object with a `graphs` map keyed by endpoint.
Each graph contains an `entry` index, `nodes` and `edges`. For example,

```json
{
  "graphs": {
    "GET /catalog/:color": {
      "entry": 0,
      "nodes": [
        {"kind":"entry","inputs":["color"]},
        {"kind":"statement","text":"lookup","effects":["search"]},
        {"kind":"statement","text":"load","effects":["mysql"]},
        {"kind":"return","responses":["200"]}
      ],
      "edges": [
        {"from":0,"to":1,"kind":"control"},
        {"from":1,"to":2,"kind":"control"},
        {"from":2,"to":3,"kind":"control"},
        {"from":0,"to":1,"kind":"argument"},
        {"from":1,"to":2,"kind":"data"},
        {"from":2,"to":3,"kind":"result"}
      ]
    }
  }
}
```

Control and call edges select reachable nodes. Data, argument, member and
result edges connect inputs to operations and operation results to their
consumers. Inferred edges are excluded. Branch labels preserve which arm
leads to a service or response. The report retains example paths as local
node indices. The optional `routes` map can add compiler facts for each key.
These include query, table and cache expression maps (`queries`, `tables`,
`cache_details`), search operators (`search_ops` with `op` and `loc`), and
`data_flow` or `control_flow` signatures with source, target and path indices.

The first three numbers printed per static layer count shared, left and right
distinct keys. Repeated sites also contribute to the difference list. Inspect
`dependencies` and `branches` separately from literal expressions and SQL.
Different spellings can compute the same value. A structural difference exits
with 1. Even identical projections remain unknown (2) for behavioral equality.
For execution-based extraction use `follow` above. Static `compare` only models the supported source subset.

### Observed graphs

```mermaid
flowchart LR
  R[Request] --> A[Validate color]
  A --> C[Redis GET]
  C -->|hit| P[Build response]
  C -->|miss| S[OpenSearch query]
  A --> S
  S -->|ranked IDs| D[MySQL reads]
  D --> P
  D --> W[Redis SETEX]
  S -->|empty| P
  A -->|invalid| E[422]
  P --> H[200]
```

Use `Capture(request)` from `equivalence` in a trusted driver. The request
is event 0. For every boundary call, `record(kind, value, *parent_ids)`
returns an event index. Include arguments, result and relevant errors in
the value. Pass actual producer IDs. Finish with
`finish(response, *parent_ids, coverage=counts)`. Store the result in
`graphs` under a shared case key. See [the driver](tests/services/test_catalog.py).

Coverage must report independent operation counts for `mysql`, `cache` and
`search`, including observed zeros. Missing counters, disconnected events,
different requests and incomplete captures yield unknown. The comparator
checks ordered events, values and directed edges, including repeated calls.
A match covers the supplied observations only. The driver must isolate each
request and capture all operations. Concurrent calls need deterministic
ordering before comparison. There is no automatic inference of runtime
dependencies from flat access logs.

### Service integration tests

With Docker available, run the following in the development environment.

```sh
python -m pip install -e '.[visual,services]'
bundle exec make services
```

This starts temporary MySQL, Redis and OpenSearch containers on random
loopback ports. The two HTTP stacks independently choose arguments, handle
cache hits and construct results. A test adapter passes operations over pipes
to shared Python drivers that execute them against real services. Only the
fixture data is used. Each side starts with an empty cache. Tests cover a
cold read, a warm read, no hits and invalid input. Mutations change SQL,
search size, TTL, a producer edge and the selected rows. The first four
leave the HTTP response unchanged. The dependency mutation tests the
recorded link itself. The suite does not test production client libraries.
