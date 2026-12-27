# Compare one converted component

**English** · [日本語](shifter-parts.ja.md) · [Guides](README.md)

A partial conversion can produce a useful library while leaving a route
unimplemented. Use `equiv traces` to check one component at a time. This
command reads recordings offline. It never runs the component. For a
complete server, also [check the handler bindings](shifter.md).

## Choose what to record

1. Call each implementation in a separate test environment you control.
   Use the same synthetic inputs, initial database state and test doubles.
   Give each case the same key on both sides.
2. In `actions`, record the input, return value and exception separately.
   Use JSON `null` for an observed absence. Omit an unrecorded field.
   For a renderer, compare parsed JSON if formatting is irrelevant.
   For a component with ordered side effects, record the hook calls
   in order, using `[]` for an observed empty sequence.
3. For writes, also record the committed rows in `sqlite` in a stable
   order. A successful return or a row count can hide a wrong value.
   List every expected case and required field independently of the
   recordings. Keep all three files private.

## Try a changed write

Install the [CLI](development.md). These synthetic recordings contain
one rendering and one update. The update returns the same row count on
both sides, but the second implementation stored `3` instead of `2`.

```sh
cases=$(mktemp -d)
cat > "$cases/original.json" <<'JSON'
{
  "render": {"actions": {"input": 0, "result": [], "exception": null}},
  "update": {
    "actions": {"input": 2, "result": 1, "exception": null, "hooks": ["check", "save"]},
    "sqlite": [[1, 2]]
  }
}
JSON
cat > "$cases/translated.json" <<'JSON'
{
  "render": {"actions": {"input": 0, "result": [], "exception": null}},
  "update": {
    "actions": {"input": 2, "result": 1, "exception": null, "hooks": ["check", "save"]},
    "sqlite": [[1, 3]]
  }
}
JSON
cat > "$cases/required.json" <<'JSON'
{
  "render": ["/actions/input", "/actions/result", "/actions/exception"],
  "update": ["/actions/input", "/actions/result", "/actions/exception", "/actions/hooks", "sqlite"]
}
JSON
equiv traces --left "$cases/original.json" --right "$cases/translated.json" \
  --requirements "$cases/required.json"
```

Expect exit **1**. Both `actions` observations match and `sqlite` reports
one difference. In `translated.json`, change `[[1, 3]]` to `[[1, 2]]` and
rerun the last command. It exits **0**. Now require hooks on every case.

```sh
equiv traces --left "$cases/original.json" --right "$cases/translated.json" \
  --requirements "$cases/required.json" --require-field /actions/hooks
```

Expect exit **2**. Neither renderer recorded hooks, so one `actions`
observation is `unknown`. Removing the update from both recordings still
leaves its required layers `unknown`. See [field requirements](runtime.md#require-individual-fields)
for JSON pointers and precedence.

Matching observations cover only the supplied cases. Check authorization,
HTTP dispatch, transaction boundaries and interactions with other components
separately.
