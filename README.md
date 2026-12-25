# Equivalence

Compare how two implementations of an HTTP endpoint compute a response. Equivalence
is a Python library. It reads a subset of Rails and Go source,
follows helper calls and asks Z3 whether a shared input can produce different
status codes or JSON values.

## Try the synthetic examples

Use Python 3.11 or newer. Run these commands from the repository root.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
```

| Endpoint | Expected result | Why |
| --- | --- | --- |
| `GET /scale/:n` | equivalent | The helper computes `3*n + 6` and the other implementation uses `(n+2)*3`. The input is restricted to signed 32-bit values and the Go result uses 64 bits. |
| `GET /step/:n` | different | At `n = 5`, one response has `active: true` and the other has `active: false`. |

### Library

```python
from equivalence import compare

report = compare("examples/ruby", "examples/go", ["/step/:n"])
assert report["endpoints"][0]["witness"] == {"path2": 5}
```

The returned object can be encoded as JSON. Treat it as private when analyzing
your own code. It may contain route templates, function names, input keys and
generated values.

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
```

The library parses files with Tree-sitter. It never imports, builds or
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
  one Ruby class or Go package, conditionals, Boolean logic, signed arithmetic,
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

## Development

```sh
python -m pip install -e .
python -m unittest discover -s tests
```

Use only synthetic examples in public contributions. See [AGENTS.md](AGENTS.md)
for the publication rules. The code is distributed under the [MIT License](LICENSE).
