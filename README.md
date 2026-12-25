# Equivalence

Compare how two implementations of an HTTP endpoint compute a response. Equivalence
is a Python library and a local CLI. It reads a subset of Rails and Go source,
follows helper calls and asks Z3 whether a shared input can produce different
status codes or JSON values. An optional replay step sends generated GET requests
to local test servers.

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

Use only synthetic examples in public contributions. See [AGENTS.md](AGENTS.md)
for the publication rules. The code is distributed under the [MIT License](LICENSE).
