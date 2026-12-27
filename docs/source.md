# Trace routes, inputs and Rails responses

**English** · [日本語](source.ja.md) · [Guides](README.md) · [Overview](../README.md)

[List route candidates](#list-route-candidates) · [Measure Rails source coverage](#measure-rails-source-coverage) · [Trace a Rails JSON response](#trace-a-rails-json-response)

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
collection paths. A literal `path:` on `namespace`, `resource` or `resources`
changes the URL prefix, including for child routes. Controller names and
parent parameter names still follow the resource and namespace declarations.
Dynamic or conflicting overrides leave the affected declarations unsupported.

For `match`, give a target or use a resource action. A literal `via:` such as
`:head` or `[:get, :post]` produces a candidate for each listed method. The
inventory accepts GET, POST, PATCH, PUT, DELETE, OPTIONS and HEAD. An empty,
dynamic, duplicated or unsupported method list (including `:all`) leaves
the whole declaration unsupported.

The inventory also recognizes Go `Handle` and `HandleFunc` calls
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
[Ruby with Prism and Psych](development.md#ruby-and-rails-compatibility) for explicit response statuses,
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
or contacting a database. Try the [small example](../examples/rails) first.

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

When an action updates a loaded record and renders it as JSON, the reader
includes the latest write to each column of that instance as a candidate
dependency of the response. A literal `only` or `except` filters those writes
for a record or an array of records. Dynamic filters, filtered hashes and
custom serializers can hide fields, so the reader skips those extra paths.
Implicit field names still leave the result `unknown`.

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
values returned or equivalence. Use [record](record.md#record-mysql-effects) for
execution evidence. Keep all reports private and use new output paths.
