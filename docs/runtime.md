# Optional runtime checks

**English** · [日本語](runtime.ja.md) · [Guides](README.md) · [Overview](../README.md)

[Local HTTP](#local-http) · [Offline traces and screenshots](#offline-traces-and-screenshots) · [Exit codes](#exit-codes)

## Local HTTP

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

## Offline traces and screenshots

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
    "sqlite": [{"count": 3}],
    "redis": [],
    "search": {"hits": 2},
    "dom": ["output"],
    "visual": "frame-A",
    "actions": ["submit"]
  }
}
```

`equiv traces` compares each of the layers shown above independently. If you
change only the SQLite count to `4` on one side, `http` still reports `match`,
but `sqlite` reports `different` and the command exits with code 1. Array order
matters, and `true`, `1` and `1.0` are distinct.

If either side supplies a layer, a missing or `null` observation on either
side yields `unknown`. An empty array is an observed empty sequence. Each
case with one or more unrecognized layers gets one `unsupported` entry marked
`unknown`. The report omits those layer names and values. A difference in a
supported layer still takes precedence.

By default, a layer omitted on **both** sides goes unchecked. To catch a
missing recording, use `--require-layer` for every case or `--requirements`
for specific cases. Save the example above as both inputs.
Use a fresh path for the requirements file. Require HTTP for every case
and SQLite for the first case.

```sh
printf '%s\n' '{"case-1":["sqlite"]}' > reports/requirements.json
equiv traces --left reports/left.json --right reports/right.json \
  --require-layer http --requirements reports/requirements.json
```

Both layers match. Remove `sqlite` from both inputs, and it reports
`unknown` with exit code 2. Repeat `--require-layer` for more layers.
The requirements file must name at least one case. Map each nonempty
case name to a nonempty list of supported layers or field pointers. A case listed only in
that file still counts. Its required layers, including the global ones,
are all `unknown`.

### Require individual fields

A required layer only needs a non-null observation. If both recorders
skip the response body, two matching statuses can hide that omission.
Use `--require-field` for each field that every case must record. For one
case, add a pointer to the list in `--requirements`. Try the original
example again with both input files unchanged.

```sh
printf '%s\n' '{"case-1":["/sqlite/0/count"]}' > reports/fields.json
equiv traces --left reports/left.json --right reports/right.json \
  --require-field /http/status --require-field /http/body --requirements reports/fields.json
```

The command exits with **2**. Both inputs have the first SQLite count,
but neither has `http.body`, so HTTP is `unknown`. Add `"body": null` to
both HTTP objects and rerun the comparison to get **0**. An explicit
field value of `null` counts as recorded. A missing or null layer stays
`unknown`. A difference in a recorded layer still wins, including a
field present on just one side.

Start each JSON pointer with a slash, the layer name and another slash.
Use zero-based array indexes without leading zeros. Escape `/` in keys as
`~1` and `~` as `~0`. A pointer also requires its layer. The report still
compares the whole layer and omits field names and values.

Use your own instrumentation to capture and normalize data. The tool does
not connect to databases or collect browser events. The pixels command
compares decoded RGBA values and reports a changed pixel count for equally
sized still images.

## Exit codes

| Code | Meaning |
| --- | --- |
| 0 | All requested checks with evidence matched |
| 1 | At least one difference, even if other checks were unknown |
| 2 | Unknown results without a difference, invalid arguments or input error |
