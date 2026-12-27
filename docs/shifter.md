# Check generated handler bindings

**English** · [日本語](shifter.ja.md) · [Guides](README.md)

Use `equiv inspect-shifter` to find the handler assigned to each route
in a complete Shifter server. The check does not
start either server, open a database or send requests.

## Try a single route

Install the [Equivalence CLI](development.md) on Linux or macOS. Set
`SHIFTER` to the absolute path of a trusted local Shifter executable
outside the application. Use the version that generated the server.
For `app` output, its reverse inspection must regenerate and check every file.
The command runs this executable, so choose it independently of the input.

```sh
work=$(mktemp -d)
mkdir "$work/source"
cat > "$work/source/main.go" <<'GO'
package main

import "net/http"

func main() { http.HandleFunc("GET /ready", ready) }

func ready(w http.ResponseWriter, r *http.Request) {
    w.WriteHeader(204)
}
GO
"$SHIFTER" app to-rails "$work/source" "$work/api"
equiv inspect-shifter --shifter "$SHIFTER" --root "$work/api" --json "$work/report.json"
```

Expect `candidates 1`. In the report, `GET /ready` maps to `endpoint0`
with kind `empty`. Keep the report private because it contains route
patterns. Choose a new output file outside the input directory.

## Compare two generation plans

Keep the same shell and generate a Go server from the Rails output.

```sh
"$SHIFTER" app to-go "$work/api" "$work/restored"
equiv inspect-shifter --shifter "$SHIFTER" --root "$work/api" \
  --against "$work/restored" --json "$work/pair.json"
```

Expect `candidates 1` and an empty `differences` list. Next, change the
original response and generate a new server.

```sh
mkdir "$work/changed"
sed 's/204/202/' "$work/source/main.go" > "$work/changed/main.go"
"$SHIFTER" app to-rails "$work/changed" "$work/revised"
equiv inspect-shifter --shifter "$SHIFTER" --root "$work/api" \
  --against "$work/revised" --json "$work/diff.json"
```

Expect `plan_difference 1` with exit code 1. Look for `response` under
`differences`. Editing the generated server directly yields `unknown`.
Keep the executable, temporary storage and output outside both inputs.

## Reproduce the files from the original source

Use `--source` with a complete `app` or an unedited, complete `project`.
Choose either `--source` or `--against`. Continue with the same files.

```sh
"$SHIFTER" project to-rails "$work/source" "$work/project"
equiv inspect-shifter --shifter "$SHIFTER" --root "$work/project" \
  --source "$work/source" --json "$work/project.json"
equiv inspect-shifter --shifter "$SHIFTER" --root "$work/restored" \
  --source "$work/source" --json "$work/roundtrip.json"
```

Both commands print `candidates 1`. Each report contains
`"reproduced_from_source": true`. Equivalence asks Shifter to regenerate
the files from a private copy of the source, repeating both steps for a
round trip. It checks the names and contents of every generated file,
including any libraries, and independently compares the declared routes.
A different source can still generate identical files.

Use separate, stable directories for source and output. For Go, supply
one HTTP package. Route discovery checks the files directly in that
directory. Build constraints that hide registrations from Shifter may
yield `unknown`. For Rails, supply the application root and pass
`--ruby` with the absolute path of a trusted Ruby interpreter compatible
with Shifter. Shifter uses Ruby to parse the source. Keep both executables
outside all input directories.

For Rails input, Equivalence replays Shifter’s `--production` only if the
output records `"production": true`. The router and the application plan
must agree. For projects the flag belongs in `application`. Native Go
output records it only in `shifted/routes.json`. Missing flags on both
sides preserve the default. Invalid flags, conflicting records or production
on a conversion from original Go source give `unknown` and exit 2.

Equivalence passes the option only when converting the original Rails
source, including before `--partial` on partial projects. Reverse inspection
and the return step of an app round trip use no flag. The independent
source inventory for `inspect-shifter --source` selects the production branch
of literal `Rails.env.production?`, `Rails.env.development?` and
`Rails.env.test?` checks in `if` and `unless`, including modifiers and
optional `else`. Other conditions or `elsif` can leave the result unknown.
The host environment has no effect. No application is started.

Separate schemas, SQL roots or route tables, unresolved routes or parts,
edits and extra files can prevent whole-server verification. An isolated
converted library cannot establish a handler's behavior.

For a partial conversion, [compare the component in isolation](shifter-parts.md).

## Check the files of a partial project

Use the same example or a fresh output from `shifter project --partial`.
Keep the original source and generated project in separate directories.
Choose the same trusted executable as above.

```sh
equiv reproduce-shifter-project --shifter "$SHIFTER" --root "$work/project" \
  --source "$work/source" --json "$work/files.json"
```

The command runs `project --partial` on a private copy and compares
directory entries and file contents, including the libraries. Exit 0
prints `reproduced` and the number of files. A changed, missing or extra
file gives `unknown 0` and exit 2. This result covers generated files only.
An unresolved route can still return 501. The command does not compare
permissions, inspect route bindings or run the application.

For a Rails source or a Go schema, pass `--ruby` with the absolute path
of a trusted Ruby interpreter. Shifter uses Active Record to check column
names. For separate Go packages, use the module root as `--source` and
preserve `go.mod`. Supply `--go-package`, `--sql-root` and `--schema` as
paths relative to that root. Do not use `..`. Repeat `--table NAME` if
you generated from a named table. The limits below also apply here.

## Require a generated endpoint for each registered route

Keep the same project and add `--require-endpoints`.

```sh
equiv reproduce-shifter-project --shifter "$SHIFTER" --root "$work/project" \
  --source "$work/source" --require-endpoints --json "$work/coverage.json"
```

Expect `reproduced`, the file count and `endpoints 1/1` with exit 0.
After reproducing the files, Equivalence matches the registrations in
`shifter-project.json` to the generated route table in order. The JSON
`coverage` object reports counts only. It includes registered routes,
generated endpoints, manual slots and application issues.

A manual slot or an application issue gives `unknown` and exit 2, even
when the files match. For example, `unknown 11 endpoints 1/2` means all
11 files matched but only one of two routes has a generated endpoint.

When `parts.flows.report.flows` is present, the summary and `coverage`
split the manual routes into two counts. For example,
`unknown 12 endpoints 1/3 flow_routes 1 remaining 1` means one route has
a complete handler, one has a plan for the order of operations and one
has no confirmed plan. Both of the latter routes still need work.
`manual` stays at 2. Even if `remaining` is zero, a route with only a plan
still gives `unknown` and exit 2.

Each Go `binding` or entry in a Rails action's `bindings` must match the
original method, path and target of one manual registration exactly.
One action can cover several routes. A repeated route pattern, duplicate
claim, missing registration or claim on a complete endpoint adds nothing
to `flow_routes` and gives `unknown`. The check counts assignments only.
It does not check the steps or whether the required hooks are in place.

If the same method and path pattern appear more than once, the command
counts every registration and returns `unknown` with exit 2. Changing only
a path parameter's name still gives the same pattern. For example,
`unknown 5 endpoints 3/3 manual 0 ambiguous_patterns 1 ambiguous_routes 2`
means all three registrations have handlers, but two share a pattern.
Only when patterns repeat does the command add `ambiguous_patterns` (number
of repeated patterns) and `ambiguous_routes` (all registrations for those
patterns, including the first of each) to the summary and `coverage`.

Missing file evidence, inconsistent route tables or a malformed flow
report give `unknown` without endpoint counts. This check excludes issues
in individual libraries.
It cannot establish that Shifter found every source route or that requests
reach the expected handler. It never runs the server.

## Reproduce a native Go or Rails server

Use a trusted Shifter checkout with `native to-go` and the synthetic
`testdata/native` example. Run from the checkout root. Set `SHIFTER`
to the absolute path of the matching executable and use a trusted Ruby
on your PATH. Keep both tools and the new report outside both inputs.

```sh
out=$(mktemp -d)
source_dir="$PWD/testdata/native"
ruby_bin=$(ruby -rrbconfig -e 'print RbConfig.ruby')
"$SHIFTER" native to-go "$source_dir" "$out/app"
equiv reproduce-shifter-native --shifter "$SHIFTER" --ruby "$ruby_bin" \
  --source "$source_dir" --root "$out/app" --json "$out/report.json"
```

Expect exit 0 and a line like `reproduced 26 routes 5`. File counts vary
with the Shifter version. Every file matched and the
route table has five registrations. Equivalence
checks the registration count in `shifter-native.json` against
`shifted/routes.json`. It regenerates the output from a private source copy
and compares all directory entries and file contents. The JSON report gives
`files` and `routes` without identifying the routes. An inconsistent count,
an added, edited or missing file, or a failed conversion gives `unknown 0`
with exit 2 and no counts in the report.

For the other direction use the synthetic Go input in `testdata/native-go`.
Reading Go source does not require a Ruby executable.

```sh
out=$(mktemp -d)
source_dir="$PWD/testdata/native-go"
"$SHIFTER" native to-rails "$source_dir" "$out/app"
equiv reproduce-shifter-native --shifter "$SHIFTER" \
  --source "$source_dir" --root "$out/app" --json "$out/report.json"
```

Expect a line like `reproduced 23 routes 3` and exit 0. A generated Rails project has
`routes.json` at the root and the report records `target` as `to-rails`.
In both directions, the trusted generator determines the expected file set.

The same input limits below apply. Keep the generated code private. This
check neither builds nor runs the server. It cannot establish whether every
source route was found, which handler runs or how it behaves.

If Shifter recorded `all_functions` as `true` in `shifter-native.json`,
Equivalence passes `--all-functions` to the trusted generator. This option
requires Go input. Use `--audit-gaps` to compare declarations independently
of the choice recorded in the manifest.

### Include local Go helpers

When using a Shifter version that supports `--package`, pass the Go
module root as `--source` and use the same relative entry directory for
both commands. Use `.` for a server at the module root. Try the same
synthetic input with the tools and variables above.

```sh
out=$(mktemp -d)
"$SHIFTER" native --package . to-rails "$source_dir" "$out/app"
equiv reproduce-shifter-native --shifter "$SHIFTER" --package . \
  --source "$source_dir" --root "$out/app" --json "$out/report.json"
```

Expect `reproduced 23 routes 3` with the current example. The source
limits apply to the entire module. Only the entry package contributes
registrations to the independent audit. Use a clean relative path such
as `cmd/paint`. Keep it within one module and outside vendor directories.
The check requires a single explicit Go version of 1.22 or later in a
plain, unquoted `go.mod` of up to 1 MiB. It rejects `godebug` settings.
It cannot verify a workspace, source directives or environment overrides.

For generated local helpers, `--audit-gaps` follows calls from each handler
through registered functions and methods in the entry package. It checks
for cycles, a unique definition and matching argument counts. For a linked
function from another local package, a reachable bare return or explicit
`return nil` leaves the calling handler unresolved. In simple branches of
that function every path must return a value before the final `nil`
added by the generator. Variadic arguments, splats and complex control
flow may remain unresolved. Record results separately to check the values
of expressions at runtime.

## Check a schema without the server

Use a trusted Shifter version with `schema to-sqlite`. From the Shifter
root, use the same absolute `SHIFTER` path as above. Keep the source,
new destination, tools and new report separate.

```sh
out=$(mktemp -d)
source_dir="$PWD/testdata/native-schema"
ruby_bin=$(ruby -rrbconfig -e 'print RbConfig.ruby')
"$SHIFTER" schema to-sqlite "$source_dir" "$out/db"
equiv reproduce-shifter-schema --shifter "$SHIFTER" --ruby "$ruby_bin" \
  --source "$source_dir" --root "$out/db" --json "$out/report.json"
```

Expect `reproduced 1` and exit 0. The example has two tables, five columns
including IDs, one index and one foreign key. Only `schema.sql` may appear
in the destination. After checking an exact regeneration, Equivalence reads
the Rails declarations and SQL separately. It never executes the source
or the SQL. The JSON gives totals in `source` and `generated`. Each entry in
`differences` counts objects missing on either side or changed under the same
name. Moving a column can also change the positions of later columns.

- A difference gives `different 1` and exit 1, even for a repeatable omission.
  Checks include column order, type, nullability, defaults, primary keys,
  index fields and uniqueness, foreign key actions and FTS5 options.
- Failed regeneration or unsupported declarations give `unknown` and exit 2.
  Use literal Rails 8.0 through 8.2 or unversioned schemas, simple names
  and decimal literals. Escapes, dynamic expressions, some English plurals
  and arbitrary initializers are outside the scope. Supply the original
  inflection rules if present. Neither database contents nor runtime
  constraints are tested.

## Find missing implementations and tests

Add `--audit-gaps` to either reproduction command for projects or native
servers above. After matching the files, Equivalence reads the source
and generated routes separately. It does not start either server.
The JSON report uses one-based positions in `routes.json`:

- `gaps.unimplemented` lists manual slots even when they have a flow plan.
  `ambiguous` lists repeated patterns. `component_issues` sums part issues.
- `source` and `generated` list `absent` routes and count extra, unresolved
  and duplicate candidates. A language mismatch or an unavailable inventory
  also blocks success. Named Go tables have no independent inventory.
- For native servers, `unresolved_handlers` lists routes whose generated
  implementation is missing or cannot be traced. The Go check follows
  bindings, public methods, simple delegation and explicit replies or
  implicit HTML views. A call on literal `self` can delegate to a private
  method if the generated dispatch function is present and forwards the
  receiver and arguments. For calls with no arguments the check also looks
  for required positional and keyword arguments in the selected method.
  The Rails check follows the resolver, factory,
  registrations and response operations. For a generated `http.Redirect`
  call it also checks the writer and request, the Location header set
  before the status, and the headers returned to Rack. Both checks read syntax trees.
  Unrecognized code shapes can remain unresolved. A matching response
  recording cannot fill in a missing handler. These checks cannot prove
  that a response runs on every path or has the right contents.
- For native output, `declarations` compares the original definitions with
  generated registrations, including code without an HTTP route. A missing
  registration can be intentional. For example, a generator may exclude
  background jobs or skip Go functions unreachable from the chosen factory.
  For Rails, the check counts classes (`missing_classes`) and methods
  (`missing_methods`) declared explicitly or via macros such as `attr_reader`
  in `app/**/*.rb`. For Go it checks functions (`missing_functions`) and methods
  (`missing_methods`) in the entry package, excluding tests and other packages.
  Missing bodies count as omissions, as do mismatched parameter counts or
  variadic parameters when translating from Go. Dynamic method definitions
  and build constraints can make the comparison unavailable.
  A positive count or an `unavailable` comparison leaves the result at
  `unknown`, even with matching responses on every route. These checks
  cannot establish that a method body implements the same behavior.
- For native Rails to Go, `schema` gives the same difference counts when
  either side has a schema. A missing or unreadable counterpart sets
  `unavailable`. Either a difference or an unavailable check leaves the
  native audit at `unknown`, with the route findings still visible.
- `untested` lists routes without a passing 2xx case. Without recordings,
  all routes remain here. `failed_cases` and `unassigned_cases` count
  failed checks and cases without a unique route, respectively.

To include recordings, use `--evidence cases.json` instead. Keep this local
file separate from the inputs and report. Supply a regular JSON file of at
most 4 MiB with exactly three objects, `source`, `generated` and `contracts`.
Key each by the same case names (up to 4,096). Use the two applications'
`http+state` observations and the [independent checks](jobs.md) accepted by
`equiv flows`. For example, the `contracts` entry for a read returning no
content can be `{"read":{"status":204,"body":""}}`. Require both status and
body, plus expected `state` for writes and any read that changed rows. Both observations must agree with
each other and with the checks. For 301, 302, 303, 307 and 308 include a
single `Location` in the expected `headers` and in both recordings. Use
nonempty printable ASCII without spaces. Header names ignore case. Values
must match exactly. Even a passing redirect or client error leaves a route
in `untested` unless it also has a passing 2xx case.

Use a plain ASCII request path without escapes, dot segments or a query
string. Both requests must match a single registration with the same method.
An ambiguous match earns no credit. Any gap gives `unknown` (exit 2).
`reproduced` (exit 0) covers only these files, static candidates and supplied
cases. The check cannot establish the origin of a recording, discover every
dynamic route, verify actual dispatch or rule out untested branches.

### Catch a case missing from both runs

Write a separate plan before collecting observations. Pass `--test-plan plan.json`
to either reproduction command. This enables the gap audit even without
`--evidence`. Keep the plan outside both inputs. Use separate regular JSON
files of at most 4 MiB each. In this mode the plan contains the contracts
directly and the recording contains only `source` and `generated`.

Each planned case needs an exact `request` as well as the checks above.
For example, put a positive case and a missing item on the same route.

```json
{
  "present": {"request":{"method":"GET","path":"/bins/1"},"status":200,"body":{"size":1}},
  "missing": {"request":{"method":"GET","path":"/bins/2"},"status":404,"body":""}
}
```

`gaps.missing_cases` counts planned names missing on one or both sides.
`unplanned_cases` counts extra names on either side. Each name counts once
per category. A missing case can also be a failed or unassigned case.
Omitting both recordings of the 404 leaves one missing case, even if the
200 passes. With no observations both cases are missing. Any such gap
gives `unknown` and exit 2. Matching the entire plan can still miss behavior
left out of the plan itself.

## HTTP and SQLite evidence

Each row identifies a handler and its planned status. For SQLite reads
and writes, `sqlite` summarizes the operation. For explicit SQL, it also
counts bindings from the path and, for commands, from the JSON body.
When declared, the report includes input errors, database errors and
responses for missing rows or zero affected rows. A write needs a recognized
disabled-write check returning 503 in the generated code. This check
cannot tell whether an operator enabled writes.

For a Rails create or update with presence checks, `sqlite.required_strings`
counts the text columns that must have a value. A blank value, including
whitespace alone, gives `sqlite.validation_status` **422**. Before saving
an update, the handler checks the submitted changes together with the
existing row. Omitted fields keep their values. The plan cannot tell
whether a particular row will pass.

`--against` reports a change to the set of required columns as `validation`,
even when the count stays the same. It omits the names and ignores their
order. Changes to permitted input still appear as `filter`. An empty list,
duplicate names or a name that does not identify a text column gives `unknown`.

Rails route constraints in `digits` must name distinct whole path segments.
An empty list, a prefixed capture or a missing parameter gives `unknown`.
A change appears under `route` when comparing plans. For a Go root wildcard
with `empty_tail: true`, the generated Rails declaration can use `/(*rest)`.
The check requires the empty default and a binding to the original `/*rest`.
This does not establish dispatch for the root request.

For a Rails collection that first checks a parent by ID,
`sqlite.parent_lookup` describes the extra SELECT. Its `segment` is the
path position, counting from 1 including fixed parts. The first argument
of the collection query (`binding` 1) uses the parent's ID. The count in
`path_bindings` covers the collection query only. A parent with no children
gives an empty list. A missing parent gives a 404 response.
The comparison labels changes to the parent table as `parent_lookup` and
changes to the 404 body as `missing`. It omits both values. An incomplete
lookup leaves the result `unknown`.

A Go list and a single-row query can share an error handler. Its
`missing_status` does not imply a parent lookup. In the generated list
handler, an empty result returns an empty list. The report keeps the
database failure status and labels changes to the shared missing-row
response as `missing` when comparing plans.

For a Go lookup that checks a signed decimal integer before querying,
`path_checks` lists the checks in execution order. Each `go_int64` check
identifies the path segment, the status on invalid input and the SQL
argument positions that use the parsed integer. Positions start at 1
and count static segments too. For example, on `/items/:area/:id`,
`"segment": 2` with `"bindings": [3]` means that the area supplies the
third argument. A separate use of its raw string does not count as an
integer binding. A missing, duplicate or unused check leaves the result
`unknown`.

A change in check order, status or error message appears as
`path_checks` in `differences`. A change in SQL argument order appears
as `bindings`. Neither label discloses the error message.

`--against` aligns normalized route patterns. It compares the origin
language, order, capture names, defaults, response data, column types,
record filters, SQL text, argument order, JSON input rules and error
branches. It ignores the target language, original handler names, source
files and line numbers. Moving a filter declaration to a different byte
column also has no effect. Changing an UPDATE literal or even just the
spacing in the SQL can produce `sqlite_sql`. Reports omit SQL, argument
values and bodies.

For `rails_redirect`, the destination is part of the response even though
Shifter stores it in the route's target field. The comparison checks its
path and optional final parameter. For `go_json_object`, it checks the order,
names and literal values of the fields and the position of an optional UTC
timestamp. A change appears as `response` without disclosing the destination
or the fields. An unbound redirect parameter or multiple clock fields give
`unknown`. The check neither follows redirects nor compares live timestamps.

For `go_calculation`, a GET handler reads one signed decimal path value
and calculates JSON numbers or booleans. In `path_checks`, `bits` is the
accepted input width (8, 16, 32 or 64). The result of parsing is always
`go_int64`. Arithmetic wraps at 64 bits even for a narrower input.

Equivalence checks up to 32 fields in ascending key order. Each expression
must use the input and fit in 63 tokens. It accepts signed 64-bit integers,
addition, subtraction, multiplication and an optional final comparison.
An invalid plan gives `unknown`. Changing `>=` to `>` gives a `response`
difference. Changing the accepted width gives `path_checks`. Reports omit
the keys and expressions. This compares plans without evaluating the math,
so different expressions can still produce the same values.

To check actual effects, record the HTTP response and the committed
SQLite rows for each case. Use [offline traces](runtime.md#offline-traces-and-screenshots)
with `--require-layer http --require-layer sqlite` so missing observations
on both sides stay visible. To catch an incorrect result shared by both
apps, use `equiv flows` with `http+state` recordings and
[independent contracts](jobs.md#check-response-headers-and-ids-across-requests)
for headers, saved rows and IDs across requests.

## Interpret the result

For `app` output, Equivalence makes a private copy and checks the manifest
digest. It runs Shifter in the reverse direction on the copy without
specifying a destination. Shifter regenerates the files in memory and
checks their contents. For both `app` and `project`, Equivalence compares
the plan, the generated route table and the declarations found by
[route inventory](source.md#list-route-candidates).

- Exit **0** means every route has a unique candidate. A handler number
  is local to this build. The report cannot establish the original
  source's identity, actual dispatch or equal behavior.
- Exit **1** means `plan_difference`. The count is the number of patterns
  with changes, including additions and removals. Runtime results can
  still agree.
- Exit **2** means missing evidence or a command error. The report gives
  `unknown` and no candidates for edited or incomplete bundles, `project`
  output without source, unsupported declarations, duplicate patterns and
  failed verification of either input. Argument and output errors can prevent a report.

Use a stable directory with only regular files and directories. The
check rejects symlinks, more than 128 entries, directories nested over
five levels, files over 4 MiB, totals over 32 MiB and more than 4,096
routes per application. SQL statements are limited to 16,384 characters.
Each Shifter check gets 30 seconds. The original source may have up to 4,096
entries and 16 directory levels, with the same file and total size limits.
Keep temporary storage outside every input. Use [runtime checks](runtime.md) for observed behavior.
