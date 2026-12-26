# Equivalence

**English** · [日本語](README.ja.md)

Compare how two implementations of an HTTP endpoint compute a response. Equivalence
is a Python library and a local CLI. It reads a subset of Rails and Go source,
follows helper calls and asks Z3 whether a shared input can produce different
status codes or JSON values. An optional replay step sends generated GET requests
to local test servers.

| What would you like to check? | Start here |
| --- | --- |
| Which calls escaped source analysis | [Check recorded requests](#check-source-predictions-against-recorded-requests) |
| Which request parameters reach a database call and a JSON field | [Trace a Rails JSON response](#trace-a-rails-json-response) |
| Which routes to test and which layers are missing | [List route candidates](#list-route-candidates) · [Check coverage](#compare-service-order-and-check-coverage) |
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

## List route candidates

Run this first to plan which requests to test. It reads source files locally
without loading application code. The same command works with two revisions
of an application.

```sh
equiv inventory --left demo/rails --right demo/go --json reports/routes.json
```

Inspect `shared`, `left_only` and `right_only`. A colon marks a variable
segment by position. A fixed prefix stays in the pattern (`v:`). A final
`*` can span multiple segments. For a simple Rails capture registered
before a matching literal, the trace reports the earlier action and
`shadowed_literal_line`. Constraints and ambiguous overlaps can prevent
resolution. The inventory reads literal Rails routes in
`config/routes.rb`, including nested resources, namespaces and member or
collection paths. It also recognizes Go `Handle` and `HandleFunc` calls
with a literal method and path, including receiver chains and simple loops
over at most 32 literal strings. Rails path scopes may include named segments
under an explicit `nested` block. A range with ambiguous control flow or
mutable bindings cannot supply path values.

Review unsupported declarations, duplicates and syntax errors on each side.
A resource can generate several candidates. Conditions, controller bindings,
custom mounts and middleware may change the effective routes. Use
`--transparent-block NAME` only for a custom Rails block you have checked
does not change paths. This assumption is saved in the report. A shared
candidate does not imply equal behavior or even an active registration.

## Measure Rails source coverage

`audit-rails` reads local files without starting the application. It uses
Ruby with Prism and Psych (tested on Ruby 4) for explicit response statuses,
implicit calls in jobs and the syntax of `config/recurring.yml`. It never
evaluates templates. Use `--environment` to override `production`. Repeat
`--endpoint` to include JSON traces. Omit `--expected` for discovery alone.

Write independent positive and negative examples in `labels.json` before
checking results. Each group and fact combination must be unique.

```json
[
  {"group":"input","fact":["GET /stations/:station_id/readings","station_id"],"expected":true},
  {"group":"query","fact":["GET /stations/:station_id/readings","Station","destroy"],"expected":false}
]
```

```sh
equiv audit-rails --root examples/rails \
  --endpoint 'GET /stations/:station_id/readings' \
  --expected labels.json --json reports/audit.json
```

| Group | Fact elements in order |
| --- | --- |
| `input`, `output` | Endpoint, input name or response field |
| `query` | Endpoint, model, operation |
| `path` | Endpoint, input name, response field (data dependency) |
| `status` | Controller file, action, response method, explicit symbol without `:` or number as text |
| `jobs`, `calls` | Job class alone for a declaration, or class and method called in `perform` |
| `enqueues` | File, line, optionally job class |
| `batches` | Target alone, or task name, target line, target, conditional flag |
| `definitions` | Task name alone, or task name, file, line |

Use relative files, one-based integer lines and Boolean flags. The scan
covers controllers, models and jobs under `app` (up to 512 parsed files,
32 MiB total). It recognizes literal Active Job declarations, direct and
selected bulk enqueues, and recurring classes or single command calls.
Review conditional tasks, dynamic statuses, unresolved targets and trace
gaps separately. A candidate can appear in an unreachable branch. A missing
candidate in a partial trace tells you only what the extractor missed.

`accuracy.groups` scores only the listed facts. Unknown positives reduce
recall. The false positive rate counts false positives among decided
negatives. Always check unknown counts and endpoint completeness alongside
the rates. A wrong definite answer exits 1, gaps or unknowns alone exit 2,
and a complete scan with no label errors exits 0.

## Trace a Rails JSON response

Use `trace-rails` on a local checkout to inspect a single Rails implementation.
The command reads source files without booting Rails, running application code
or contacting a database. Try the [small example](examples/rails) first.

```sh
equiv trace-rails --root examples/rails \
  --endpoint 'GET /stations/:station_id/readings' \
  --endpoint 'PATCH /stations/:station_id/readings/:id' \
  --json reports/rails.json --html reports/rails.html
```

Open the HTML locally. Expand a path under **Response fields** and follow
the numbered links to the corresponding source files and lines.

- The station callback converts `station_id` to uppercase for
  `Station.find_by!`. The collection scope passes the lowercased `band` to
  `Reading.where` as `channel`. Both inputs affect which measurements appear.
- The update permits two values. The view reads `reading.value` for
  `/measurement/amount` and `reading.units` for `/measurement/unit`.
  The station and reading IDs select the row in both cases.

Each endpoint lists operations in `queries` with the receiver and argument
inputs separated. An output's `paths` gives one candidate chain of node IDs
per input through a database operation. `inputs` also includes direct values
such as an echoed parameter. `guard_inputs` lists inputs to conditions,
including Ruby blocks that filter or sort a collection after retrieval.
Node IDs index `nodes` within that endpoint.
Follow `parents` for data, `guards` for conditions, and `write` for the
mutation preceding an attribute read. Field patterns use `/*` for collections,
including a known relation or array passed to a named Jbuilder partial.
A join may identify the element class while leaving the SQL unresolved.

`@request.body` marks raw bytes read from the request. An initial `@` in
a parameter name is doubled. With an explicit `wrap_parameters` root and
allowlist, a nested field may also come from a flat JSON key. Both paths
remain candidates because wrapping depends on the content type and the
absence of the root. Controller calls through `super` and alternative
attribute hashes can contribute separate inputs to each written column.

For a record built from several inputs, the reader tracks individual
attributes through the first save, simple assignments in unconditional
before callbacks, and reads of related keys and collections. It also
follows route keys and statically resolvable association names. Conditional
callbacks and unresolved dynamic readers can leave gaps.

An ActiveSearch index chain appears in `queries` with `kind: "search"`
and an `index` name. An argument's `guard_inputs` lists conditions separately
from its value inputs. When an exact lookup and an index search use the same
input, check `search_paths` for an additional route through the index if
`paths` already shows the lookup.

Select up to 32 method/path patterns. Concrete path segments can select a
route. Their values and the query string are not evaluated. The reader follows
conventional controllers, literal callbacks and included concerns, strong
parameters, model associations and scopes, inline JSON and Jbuilder partials.
Use `--transparent-block NAME` as for `inventory`. If you have independently
checked that a helper passes its argument to an instance variable, you can
describe that boundary with `--assigns 'paginate=@batch'`. The report records
the assumption and leaves the result unknown. When `Gemfile.lock` lists
Geared Pagination, the reader can infer the assignment to `@page` for its
helper with a relation and optional `per_page` or `ordered_by` keywords.
Page selection is a guard. This also appears in `assumed_assignments`. An
explicit binding takes precedence.

`traced` means the reader found candidate operations and fields without a
reported gap. Missing evidence, dynamic dispatch, inferred receivers and
unsupported templates can leave an endpoint `unknown` (exit 2). Inspect
`gaps` and the individual paths even then. An Active Record chain may be lazy,
conditional or cached. These paths do not establish which SQL ran, the
values returned or equivalence. Use [record](#record-mysql-effects) for
execution evidence. Keep all reports private and use new output paths.

## Check source predictions against recorded requests

Use the Rails and Go **source directories** and two JSON maps of case IDs to raw
`mysql` or `http+state` records. The CLI reads these files offline. It requires
a local Go toolchain and never starts the inspected apps.

```sh
equiv reconcile --rails rails --go go --endpoint 'GET /gauges/:id' \
  --left reports/rails.json --right reports/go.json --json reports/review.json
```

The report keeps the paired runtime comparison in `runtime`. For each app,
`coverage` groups operations by layer, action and target. It lists source
locations and zero-based call positions within each service. A read of the same
table can involve different filters, bind values or call counts. Check the
runtime paths for those differences. Use `--require redis` to require traffic.

| Group | Interpretation |
| --- | --- |
| `both` | A candidate and an observation share an operation. Several sites may qualify. |
| `source_only` | A candidate was absent in this execution. A branch or lazy query can explain it. |
| `runtime_only` | A recorded operation has no corresponding candidate. |
| `unmeasured` | A candidate lacks a usable recording for its layer. |

Rails uses conventional table names unless overridden with `--table Gauge=readings`.
Go support covers literal `net/http` registrations, typed local calls, literal
`database/sql` queries and JSON map literals encoded to a verified response writer.
Indirect service adapters can leave calls in `runtime_only`. A concrete difference
exits 1. Unexplained observations, missing evidence or unresolved dispatch give
2 in the absence of a difference. Exit 0 applies only to the compared cases and
observed layers. Unexecuted branches and unrecorded services remain outside it.

### Change one input or stored value

Run this once per app with your own trusted `capture(request, fixture)` in a
disposable environment. It must reset the fixture before **each** invocation,
read it back independently, run the request and return
`(observed_fixture, record)`. The record can come from `Sample.record()`.
See the [service test](tests/services/test_catalog.py) for a complete driver.

```python
from equivalence.interventions import collect

spec = {
    "request": {"method": "GET", "path": "/gauges/{key}"},
    "path": {"key": {"type": "integer", "min": 1, "max": 2}},
}
initial = {
    "tables": {"gauges": {"1": {"score": 5}, "2": {"score": 9}}},
    "redis": {"latest": None},
    "search": {"first": {"rank": 1}},
}
changes = {
    "/tables/gauges/1/score": [8],
    "/redis/latest": ["warm"],
    "/search/first/rank": [3],
}
bundle = collect(spec, initial, changes, capture)
```

Save each bundle as private JSON. Pass both files to the same command with
`--trials`. The collector repeats the baseline and each single change twice.
The verifier regenerates the plan and checks the requests, initial data and
repeatability. Each side's `trials` entry lists affected JSON pointers by layer.
`measured_edges` and `query_edges` compare Rails request inputs with response
fields and changed SQL positions. A candidate at a changed position cannot
identify which binding caused the change. An unchanged trial only describes
these values. The callback determines the scope and fidelity of the evidence.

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

Run the relevant checks locally and push related commits together.
[CI](.github/workflows/ci.yml) checks the latest revision of each PR ready
for review. Changes limited to the README pairs, `AGENTS.md` and `PLAN.md`
only run the [README checks](.github/workflows/readmes.yml). Other changes
run both workflows in parallel. Merging does not trigger another run. Use
**Actions → CI → Run workflow** when a revision needs a full check.

```sh
python -m pip install -e '.[visual]' ruff==0.17.8
bundle install
go install github.com/rhysd/actionlint/cmd/actionlint@v1.7.12
make lint
make test
make mutations
bundle exec make integration
```

CI uses Python 3.11, Go 1.26 and Ruby 4.0. Put the Go binary directory on
PATH for actionlint. Integration tests use Rack and Go's ServeMux in process,
without listening on a port. They check expected responses and generated
boundary cases, then alter the price, limit, error status and error body in
temporary copies. Each counterexample must reproduce on both request stacks.
They also check a Ruby runtime override and an unsupported Go side effect.

`make mutations` runs the [route, source audit, Rails, batch, concurrency, service and arithmetic suites](tests/mutations) on a clean
copy, then changes one expression per run. CI requires an assertion failure
for every listed change. A stale mutation site, crash, skip or timeout fails
the check. These cases cover selected regressions.

With Lean 4.22.0 on PATH (see [lean-toolchain](lean-toolchain)), run
`make lean` to check the [expressions produced by the model](scripts/check_lean.py).
The CLI runs without Lean. The checks cover

- [Signed wrapping](proofs/SignedWrap.lean) for every integer result of
  addition, subtraction, multiplication and division at 8, 16, 32 and 64 bits.
- Integer addition, subtraction, multiplication, six comparisons and
  Boolean conjunction and disjunction on symbolic inputs.
- [Division and remainder](proofs/Division.lean) with Ruby's floor division
  and Go's truncation toward zero. CI applies the general lemmas to the
  generated expressions for divisors 1, −1, 3 and −3 and any integer dividend.
- [Interval bounds](proofs/Bounds.lean) for addition, subtraction and
  multiplication. CI checks generated expressions both within the signed
  range and across overflow boundaries at each supported width.
- The [joint outcome criterion](proofs/JointOutcome.lean). Given complete
  observations, a trial conflicts exactly when every serial order disagrees
  on at least one observation. CI also checks that the recorder generates
  every permutation twice for two and three jobs.
- [Scoring](proofs/Scoring.lean) for arbitrary labeled lists. The six
  outcomes partition the rows, the denominators count the intended
  populations and masking predictions as unknown cannot increase recall.
- [Delayed cache fills](proofs/CacheSchedule.lean) for one reader, one commit
  and one or more invalidations. A stale fill survives exactly when a cold
  reader samples before commit and fills after the last deletion. Z3 generates
  32 cold and warm schedules with zero or one retry. Lean checks all three
  final slot observations per schedule. Run the independent model with
  `quint test proofs/CacheSchedules.qnt --backend=typescript` (Quint 0.35.1).

The proofs assume correct observations. Parsing, driver behavior, scheduling
and whole applications remain outside the model.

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
happen to agree until one row changes. It also changes one side at a time
in Rails and Go, scoring 146 labeled observations across 33 cases including
deferred jobs and standalone batches. A separate trial drops evidence.

```sh
python tests/probes/check.py
```

### Connect a test application

1. Prepare isolated copies of the same synthetic data. Use MySQL 8, InnoDB,
   primary keys, simple identifiers and at most 10,000 rows per table. The
   reader needs SELECT access to all tables. Keep other writers and schema
   changes out of the test. Report queued jobs with `--worker` or wait for background work to finish.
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

Use `--variant` on read-only GETs to vary **one cell or one row's presence**
per copy. Point each driver and reader at the same copy. Omit the option
for writes. The recorder runs the GET twice per fixture to check stability.
Each entry in `sources` retains every observed layer, including optional
`params`, `redis`, `search`, `assembly` and `links` objects. Inspect
`paths` for affected HTTP fields and `influence` for changes by layer.

The [SQL parser](src/equivalence/sql.py) normalizes aliases and supported
pure `AND` predicates. It distinguishes positional sorting from bound
constants and keeps UPDATE modifiers and targets. `order` retains reads in
transactions and after locks, even when the [store adapter](demo/store_sql.py)
groups repeated reads. Different query strategies can produce a SQL
difference despite identical responses and saved rows.

Compare records from the same request, MySQL projection and starting rows.
A confirmed difference takes precedence over a gap in another layer or
trial. For example, an unmatched trial leaves `sources` uncertain while
a 200 versus 404 response still counts as `different`. In the absence of
a difference, gaps yield `unknown`. Invalid input or failed collection
exits with code 2. Keep all artifacts private, including cache values,
job arguments, query results and snapshots.

### Compare HTTP and stored rows without a SQL probe

Use the `http+state` profile with an independent reader, including for SQLite.
Read every row in the selected tables before the request and again after
the transaction ends. Use stable row keys and include empty tables as `{}`.
The [SQLite test](tests/integration/test_snapshot_cli.py) shows a rollback
that leaves the HTTP response unchanged.

```python
from equivalence.snapshots import evidence

scope = {"bins": ["units"]}
before = {"bins": {"a": {"units": 4}}}
after = {"bins": {"a": {"units": 3}}}
cases = {
    "reserve": {
        **evidence(scope, before, after),
        "request": {"method": "POST", "path": "/reserve", "body": {"units": 1}},
        "selection": "full-body-v1",
        "http": {"status": 204, "body": None},
    }
}
```

Serialize each application's `cases` as JSON and compare the files with
`equiv flows --left reports/left.json --right reports/right.json`. Use
the same request, starting rows, tables and columns. If selecting response
fields or headers, give that selection the same versioned name on both sides.
Optional `http.headers` values are strings or ordered lists of strings.
Header names are case-insensitive. A different selection or starting
fingerprint yields `unknown`. Record missing observations in `issues` by layer.
The adapter is responsible for complete reads and consistent projections.
Equal final rows cannot establish that no writes occurred. SQL, execution
order, caches and jobs require separate evidence.

### Generate requests from field domains

Save this specification as `domains.json`. Use a fresh output path.

```json
{
  "request": {"method": "GET", "path": "/counts/{group}"},
  "path": {"group": {"type": "integer", "min": 1, "max": 9, "value": 7}},
  "query": {"active": {"type": "integer", "min": 0, "max": 1, "value": 1}},
  "max_cases": 16
}
```

```sh
equiv generate --spec domains.json --out cases.json
```

Use the same cases for both recordings. The generator covers a baseline,
individual changes and then pairs of fields within the budget. It includes
integer edges and adjacent values, invalid values, omissions, repeated
query keys in both orders and JSON nulls. Use `integer`, `boolean`,
`string` or `enum` (with string `values`) in `path`, `query` or flat
`body`. The driver receives JSON body text as `data`. Specify up to 32
fields. The default budget is 256 cases, up to 4,096. It must fit all
single-field changes. This does not exhaust all combinations.

```sh
equiv flows --left reports/left.json --right reports/right.json \
  --baseline "0000 baseline" --html reports/inputs.html
```

The HTML and JSON reports show which paths changed within each app
relative to that case, including query arguments and response fields.
Use identical starting data and reset caches for each request. These
observations help explain the comparison and do not establish causation.

### Find dependencies using a disposable MySQL clone

For read-only GETs, `--explore` can replace hand-built variants. Give it a
separately named, disposable copy of the test database. Use identical schemas
and rows, no triggers or concurrent writers, read-only app connections and
UPDATE access **only on the selected clone columns** for the recorder.
In `counts.json`, include only requests expected to depend on the count.

```sh
equiv record --requests counts.json --driver ./test-driver \
  --database "mysql -BNr sample" \
  --explore "./test-driver --fixture trial" "mysql -BNr trial" \
  --column visits.active --max-trials 8 --require-source /body/count \
  --out reports/sources.json
```

The recorder checks table and column metadata, primary keys, rows and an
unchanged control run. It rotates through the selected non-key integer or
text fields, edits one cell per trial, then restores and verifies the rows.
The default is 16 trials, at most 128. Discard the clone after an interruption.
Only the tested values provide evidence. Repeat `--require-source` to flag
an HTTP JSON pointer as unknown when none of the trials changes it.

### Observe Redis and OpenSearch traffic

Configure the application's clients to use `EQUIV_REDIS_URL` and
`EQUIV_SEARCH_URL` supplied to the driver and worker. The recorder starts
temporary loopback relays. The following ports belong to isolated test
services on the same host. See the [catalog driver](tests/services/wire_driver.py).

```sh
equiv record --requests search.json --driver ./test-driver \
  --database "mysql -BNr sample" --redis-port 16379 --search-port 19200 \
  --out reports/services.json
```

Use one distinct port per service per fixture, in baseline then trial order.
The [relays](src/equivalence/services.py) compare supported Redis data
commands, arguments, expiration and replies, and JSON OpenSearch requests
and results excluding top-level `took`. Use serial calls, plain unauthenticated
local services and uncompressed JSON with a known request length. Frames
and bodies are limited to 4 MiB. Unsupported traffic, concurrent calls to
one service or no observed call to a configured service in a case leave gaps.
Keep service state deterministic across repeats.

### Compare service order and check coverage

If a cache entry is deleted before MySQL commits, another request can put
the old value back. Use `--timeline` with at least one service port to
distinguish this from deletion after commit. Keep each driver, worker and
relay in the same loopback network namespace. Use serial database calls.

```sh
equiv record --requests writes.json --driver ./test-driver \
  --database "mysql -BNr sample" --redis-port 16379 --timeline \
  --out reports/write-left.json
```

The bundled Rails and Go SQL probes acknowledge each statement through
`EQUIV_SQL_EVENTS`. A [custom driver](tests/services/update_driver.py)
opens a new TCP connection to that loopback address after each statement,
sends `SQL 0\n`, `SQL 1\n` and so on, and waits for `OK\n` before continuing.
Start at zero for each request and each job. The timeline interleaves SQL,
Redis and search calls by position. Worker sequences appear under `jobs`.
Missing markers and observed overlaps leave the order unknown. This
protocol cannot reconstruct concurrent database calls or unreported work.

Record the other implementation with the same inputs and independent data.
Require every layer you rely on, even if both drivers might omit it.

```sh
equiv flows --left reports/write-left.json --right reports/write-right.json \
  --require-layer redis --require-layer timeline \
  --html reports/writes.html --json reports/writes.json
```

For mixed cases, `--requirements file.json` accepts a map such as
`{"write":["redis","timeline"],"listing":["search"]}`. Missing cases and
required observations become `unknown`. The report lists unrecorded layers,
including optional ones. A confirmed difference still takes precedence.

The separate `impact` field helps prioritize review. `behavior` includes
responses, saved data, external service interactions, ordering, job and
fixture differences. `implementation` flags changes confined to internal
projections or SELECT statements with matching observed effects. A changed
filter can still be a defect. Check more inputs and fixtures. Both kinds of
difference retain `different` and exit code 1.

### Evaluate known differences

Label test cases independently of the tool. For an intentional change to
cache invalidation order, save the following as `labels.json`.

```json
{"write":{"http":"match","state":"match","timeline":"different"}}
```

```sh
equiv flows --left reports/write-left.json --right reports/write-right.json \
  --expected labels.json --json reports/scores.json
```

Include at least one label per case. Labels also require the corresponding
observations. Each labeled case and layer counts once. The report gives
precision, recall, false positive rate and the fraction unknown, with numerators and denominators
for each layer and overall. Unobserved positive cases count against recall.
False positive rate is FP / (FP + TN). An undefined rate is null.
Inspect `accuracy.mistakes` for missing observations
and incorrect verdicts. Confirmed differences and incorrect definitive
verdicts exit with code 1. Gaps alone exit with code 2.

### Include background jobs

Use `equiv record --worker` to start a second driver process, or pass a
worker command after the flag. Use an isolated test queue with no other
consumers. Return a `jobs` array in every foreground reply, empty when no
jobs were enqueued. Each item needs a unique local `id`, stable `kind`
and `args` object or array. The worker receives one line per job and must
echo the token and ID in a single reply after the work settles.

```json
{"token":"t","job":{"id":"j","kind":"count","args":{"group":7}}}
```

```json
{"token":"t","id":"j","status":"completed","attempts":1,"sql":[],"jobs":[]}
```

Report `completed` or `failed`, all SQL and any child jobs. Include
`attempts` for retries and optionally `result`. The recorder processes
jobs breadth-first and compares parent relationships, arguments, outcomes,
service calls and committed changes at each step. Local IDs and tokens
are excluded. Defaults are `--max-jobs 64` per request and
`--job-timeout 90` seconds per reply. Incomplete execution cannot establish
a match. Only jobs supplied by the driver participate. To test overlapping
work, use [concurrent jobs](#check-concurrent-jobs).

### Check publication after commit

The SQL recorder keeps bind diagnostics outside the compared layers.
`bindings.request` and `bindings.jobs` use zero-based statement and job
indices. `driver` contains converted arguments. Rails also includes `before`
when every original value is available. Strings use SHA-256 digests.
Compare these with the independently read row changes under `state`.
Bind positions alone do not identify the destination column.

To observe publication order, mark **queue acceptance** synchronously.
Use `SQLTrace.capture(enqueues: true)` and call `trace.enqueue(id)` on
the yielded trace, or call `trace.Enqueue(id)` in Go. Return the third
Ruby result or Go's `trace.Enqueues()` as `enqueues` alongside `jobs`
in the driver or worker reply. Each entry pairs a local job ID with
`after`, the count of completed SQL calls including transaction boundaries.
Use an empty list for no jobs. The recorder checks identity and order,
then retains only the counts. Legacy recordings lack timing evidence.

Pass `--publish-after-commit KIND` to `equiv flows` when each case must
have exactly one job of that kind. Use `@request` for the foreground.
The selected operation must write in one explicit transaction, commit,
then publish exactly once. A separate read must show a change in a written
table. Reads do not count as writes. Missing evidence, retries or an
ambiguous selection yield `unknown`. This check requires raw SQL captures,
one synchronous execution context and an isolated database and queue.

Each side's `publication` result is independent of pairwise agreement.
A violation exits 1 even if the implementations match. Unresolved evidence
exits 2 unless a difference or violation was found. The [Lean proof](proofs/Publication.lean)
checks the order rule given faithful events and a durable-change flag.
It cannot establish that the correct row or value changed.

### Set acceptance criteria per case

Use `equiv flows --contracts checks.json` with the usual `--left` and
`--right` files. Write expectations from the intended behavior of a
disposable fixture. Copying a capture can preserve a bug shared by both apps.
For example, a rejected request should leave no work behind.

```json
{
  "reject": {"status": 422, "state": {}, "jobs": [], "no_writes": true},
  "save": {
    "status": 200,
    "body": {"saved": true},
    "state": {"items": {"[5]": {"before": null, "after": {"id": 5, "units": 2}}}},
    "jobs": [{"kind": "notify", "args": {"id": 5}, "parent": null}],
    "publish_after_commit": "@request"
  }
}
```

- Supply a nonempty contract for each case. Omitted checks make no claim.
  A missing case, rule or required observation is unknown. The checks use
  unprojected MySQL request or batch recordings. Pin inputs with an exact
  `request` or `batch` object. `status` and `body` check the response separately.
- `state` is the exact net delta after drained work. Include every changed row,
  keyed by the compact JSON array of its primary key values. Use full rows
  and null for a missing row. An empty delta also allows rolled-back writes.
- `jobs` requires the exact ordered list of completed jobs, including a
  standalone batch root. Parents are zero-based indices or null for roots.
  `no_writes` checks recorded SQL for inserts, updates and deletes, including
  rollbacks, and checks intermediate and final row changes. Both checks
  need job evidence. Use `--worker` and return an empty job list when idle.
  `publish_after_commit` applies the order rule above to this case alone.
  Omit the global publication flag when using contracts.
- Inspect `contract_counts` and each side's `contract` checks separately from
  the pairwise result. Failure paths point into the checked fields or recorded
  effects. A difference or violation exits 1, incomplete checks exit 2, and
  complete agreement exits 0. Keep contracts and reports local.

The [driver tests](tests/probes/check.py) include two implementations that
agree on a wrong update and a rejection that still publishes a job.

### Compare standalone batches

Use `--batches` for a scheduled task with no HTTP request. Each entry in
`batches.json` names one root job. Use a stable `kind` and an object or array
of `args`. Start each application from the same data in separate test databases.

```json
{"weekly":{"kind":"recalculate","args":{"bucket":3}}}
```

```sh
equiv record --batches batches.json --driver ./left-driver \
  --database 'mysql -BNr left_test' --out left.json
equiv record --batches batches.json --driver ./right-driver \
  --database 'mysql -BNr right_test' --out right.json
equiv flows --left left.json --right right.json --html batches.html
```

The driver receives the worker messages above, including an ID assigned by
the recorder. By default the driver also handles descendants. Use `--worker`
for a second process. The job budget includes the root. Use the recorder's
relays for Redis or OpenSearch and `--timeline` to check call order.
The report compares each step and the net database change. Identical failed
jobs, inconsistent records or different starting data cannot establish a match.
Cases run serially and can change the next case's starting data. For
`--baseline` comparisons, ensure the starting data is identical across cases.

### Check concurrent jobs

`equiv races` tests whether concurrent work produces an outcome that no
serial order can explain. For example, make two workers read the same
counter before either writes. Two increments should add two even if the
read values coincide. See the [Rails](tests/probes/probe.rb) and
[Go](tests/probes/main.go) drivers and the [lost update test](tests/probes/check.py).

**Use only disposable fixtures with no other writers.** Supply trusted
drivers and reset commands. Each reset runs before every trial and once
after each case. It must restore all rows and any relevant sequences.
Keep time, random values and other external inputs deterministic.
Save the following case in `races.json`.

```json
{"increments":{"jobs":[{"kind":"increment","args":{"id":2}},{"kind":"increment","args":{"id":2}}],"checkpoints":["read"],"trials":2}}
```

```sh
equiv races --cases races.json --driver ./left-driver \
  --database 'mysql -BNr left_test' --reset ./reset-left --out left-races.json
equiv races --cases races.json --driver ./right-driver \
  --database 'mysql -BNr right_test' --reset ./reset-right --out right-races.json
equiv flows --left left-races.json --right right-races.json --html races.html
```

You can use MySQL, Redis and OpenSearch individually or together. For a
counter stored in two services, use the same case with a driver and reset
command that handle both stores.

```sh
equiv races --cases races.json --driver ./counter-driver --reset ./reset-counters \
  --redis-port 16379 --redis-key tally --search-port 19200 --search-doc totals/1 \
  --out counters.json
```

- Use separate unauthenticated loopback ports. Each process must use its
  own `EQUIV_REDIS_URL` and `EQUIV_SEARCH_URL` relays. Reset the fixtures
  directly. The recorder independently reads each target before and after
  every trial. See the [service driver](tests/services/race_driver.py).
- Repeat each target option for up to 64 names per service. Use Redis DB 0
  without expiration (strings, hashes, lists, sets or sorted sets). Specify
  OpenSearch documents as `index/id` in existing indices. The recorder checks
  real-time `_source` values or confirmed absence. It accepts single-document
  `_doc` operations and `POST _update`. Conditional writes must use the version
  read by that job. Bulk operations and search visibility are outside the test.
- Each trial must cover all named targets. A changing value needs an observed
  write. Gaps or unsupported calls prevent a `consistent` verdict.

Each of 2 or 3 jobs runs in a fresh process using the job message above.
At each shared checkpoint (1–16 distinct names, in order), flush a line
such as `{"token":"t","id":"j","checkpoint":"read"}` and wait. Once all
workers reach that point, each receives a line such as
`{"token":"u","id":"j","resume":"read"}`. Echo the **new token** on
the next checkpoint or completion. A completion must include a `result`
(explicit `null` is allowed), a SQL trace and `jobs: []`. Use `sql: []` when
the job only calls the relays. Each job must perform observable work.
The default `--job-timeout` is 90 seconds per exchange or reset.

The recorder runs every serial order twice, then runs the jobs concurrently
2–20 times (`trials`, default 2). The net MySQL change, final Redis and
OpenSearch values and each job's status and result in input order must fit
**one serial order**. If only A then B explains Redis and only B then A
explains OpenSearch, the trial conflicts.
The report retains SQL and retry counts. A successful retry alone is legal.

- `consistent` (exit 0) means every observed outcome fits a serial order.
- `conflict` (exit 1) lists the trial and paths excluding each order.
  A later timeout does not erase an observed conflict.
- `unknown` (exit 2) covers unstable controls or incomplete observations
  without a witnessed conflict. A blocked checkpoint alone proves nothing.

`flows` compares the serial traces and verdicts under the `races` layer.
Use `--require-layer redis` or `--require-layer search` to require the
corresponding service observations. Two identical conflicts cannot pass.
Coverage is limited to the selected targets, job results and schedules
observed at the checkpoints. Live queue scheduling and child jobs are excluded.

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

### Exercise raw query inputs

Add `--probe-query n` to a GET whose query does not already contain `n`.
Each path expands to 13 requests including omission, blank, reordered and
identical duplicates, malformed digits and signed integer boundaries. The
32-case cap still applies. The [integration test](tests/integration/test_raw_query.py)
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
