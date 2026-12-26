# Compare complete endpoint graphs

**English** · [日本語](graphs.ja.md) · [Guides](README.md) · [Overview](../README.md)

[Compiler exports](#compiler-exports) · [Observed graphs](#observed-graphs) · [Service integration tests](#service-integration-tests)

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

## Compiler exports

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
For execution-based extraction use [`follow`](follow.md). Static `compare` only models the supported source subset.

## Observed graphs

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
`graphs` under a shared case key. See [the driver](../tests/services/test_catalog.py).

Coverage must report independent operation counts for `mysql`, `cache` and
`search`, including observed zeros. Missing counters, disconnected events,
different requests and incomplete captures yield unknown. The comparator
checks ordered events, values and directed edges, including repeated calls.
A match covers the supplied observations only. The driver must isolate each
request and capture all operations. Concurrent calls need deterministic
ordering before comparison. There is no automatic inference of runtime
dependencies from flat access logs.

## Service integration tests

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
