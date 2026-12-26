# Check source predictions against recorded requests

**English** · [日本語](reconcile.ja.md) · [Guides](README.md) · [Overview](../README.md)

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

## Change one input or stored value

Run this once per app with your own trusted `capture(request, fixture)` in a
disposable environment. It must reset the fixture before **each** invocation,
read it back independently, run the request and return
`(observed_fixture, record)`. The record can come from `Sample.record()`.
See the [service test](../tests/services/test_catalog.py) for a complete driver.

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
