# Check generated handler bindings

**English** · [日本語](shifter.ja.md) · [Guides](README.md)

Use `equiv inspect-shifter` to find the handler assigned to each route
in a complete server generated with `shifter app`. The check does not
start either server, open a database or send requests.

## Try a single route

Install the [Equivalence CLI](development.md) on Linux or macOS. Set
`SHIFTER` to the absolute path of a trusted local Shifter executable
outside the application. Use the version that generated the server.
Its reverse `app` inspection must regenerate and check every file.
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

## HTTP and SQLite evidence

Each row identifies a handler and its planned status. For SQLite reads
and writes, `sqlite` summarizes the operation. For explicit SQL, it also
counts bindings from the path and, for commands, from the JSON body.
When declared, the report includes input errors, database errors and
responses for missing rows or zero affected rows. A write needs a recognized
disabled-write check returning 503 in the generated code. This check
cannot tell whether an operator enabled writes.

`--against` aligns normalized route patterns. It compares the origin
language, order, capture names, defaults, response data, column types,
record filters, SQL text, argument order, JSON input rules and error
branches. The target language, original handler names and source locations
may differ. A change to a literal in an UPDATE and even whitespace in SQL
can both produce `sqlite_sql`. Reports omit SQL, argument values and bodies.

To check actual effects, record the HTTP response and the committed
SQLite rows for each case. Use [offline traces](runtime.md#offline-traces-and-screenshots)
with `--require-layer http --require-layer sqlite` so missing observations
on both sides stay visible.

## Interpret the result

Equivalence makes a private temporary copy and checks the manifest
digest. It runs Shifter in the reverse direction on the copy without
specifying a destination. Shifter regenerates the files in memory and
checks their contents. Equivalence checks the returned plan against
the manifest, the generated route table and the declarations found by
[route inventory](source.md#list-route-candidates).

- Exit **0** means every route has a unique candidate. A handler number
  is local to this build. The report cannot establish the original
  source's identity, actual dispatch or equal behavior.
- Exit **1** means `plan_difference`. The count is the number of patterns
  with changes, including additions and removals. Runtime results can
  still agree.
- Exit **2** means missing evidence or a command error. The report gives
  `unknown` and no candidates for edited or incomplete bundles, editable
  `project` output, unsupported declarations, duplicate patterns and
  failed verification of either input. Argument and output errors can prevent a report.

Use a stable directory with only regular files and directories. The
check rejects symlinks, more than 128 entries, directories nested over
five levels, files over 4 MiB, totals over 32 MiB and more than 4,096
routes per application. SQL statements are limited to 16,384 characters.
Each Shifter check gets 30 seconds. Keep the temporary directory
outside the input. Use [runtime checks](runtime.md) for observed behavior.
