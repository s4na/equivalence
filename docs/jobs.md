# Check jobs, batches and concurrent updates

**English** · [日本語](jobs.ja.md) · [Guides](README.md) · [Overview](../README.md)

- [Include background jobs](#include-background-jobs)
- [Check publication after commit](#check-publication-after-commit)
- [Set acceptance criteria per case](#set-acceptance-criteria-per-case)
- [Compare standalone batches](#compare-standalone-batches)
- [Check concurrent jobs](#check-concurrent-jobs)

See [batch discovery, schedules and replay](batches.md) for interrupted work
and [Rails observations](rails.md) for callbacks, Sidekiq and Solid Queue.

Start with the [recording setup](record.md), then choose which work to compare.

## Include background jobs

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

## Check publication after commit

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
exits 2 unless a difference or violation was found. The [Lean proof](../proofs/Publication.lean)
checks the order rule given faithful events and a durable-change flag.
It cannot establish that the correct row or value changed.

## Set acceptance criteria per case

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
  unprojected MySQL request or batch recordings or the
  [HTTP and row snapshots](record.md#compare-http-and-stored-rows-without-a-sql-probe)
  profile. Pin inputs with an exact `request` or `batch` object. Check `status`
  and the entire recorded `body` separately. A recorder that projects the
  body cannot establish agreement on omitted fields.
- `state` is the exact net delta after drained work. Include every changed row,
  using the stable keys from your snapshots or, for MySQL, the compact
  JSON array of each row's primary key values. Use full rows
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

The [driver tests](../tests/probes/check.py) include two implementations that
agree on a wrong update and a rejection that still publishes a job.

### Check response headers and IDs across requests

For example, a successful save can return a different ID from the one
written to storage. Use the following contract with two `http+state` cases.
Record the complete decoded body, just the selected headers and the rows
read after commit. Here the stable row key is `A/B` and the second response
is an array.

```json
{
  "save": {
    "status": 201,
    "headers": {"Content-Type": "application/json"},
    "same_ids": [[
      "/save/http/body/id",
      "/save/state/bins/A~1B/after/id",
      "/view/request/query/id",
      "/view/http/body/0/id"
    ]]
  },
  "view": {"status": 200}
}
```

- `headers` checks the exact selected map, including repeated values in order.
  Names ignore case. A string equals a one-element list. A recorded empty map
  means no selected headers were present. A missing map or ambiguous names
  give `unknown`. A missing key in a recorded map can prove a violation.
- Each `same_ids` group compares two or more distinct JSON pointers on one
  side. Start with a case from this file, then `request`, `http/body` or
  `state/<table>/<key>/before` or `after` and the field path. Include the
  current case in every group. Escape `/` as `~1` and `~` as `~0`. Array
  indices start at zero. IDs must be equal integers or equal nonblank strings.
  A recorded null, a type mismatch or a different ID violates the contract.
  Missing evidence gives `unknown` unless a violation is already known.
- If both apps save ID 4 and return ID 5, the pair matches but the command
  exits 1. The ID check identifies the group as `/same_ids/0`. It checks
  only the named fields. Use `body` and `state` for exact expected contents.
  Record operations in order on the same fixture. The check cannot verify
  their execution order and does not remap IDs between apps.

## Compare standalone batches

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

## Check concurrent jobs

`equiv races` tests whether concurrent work produces an outcome that no
serial order can explain. For example, make two workers read the same
counter before either writes. Two increments should add two even if the
read values coincide. See the [Rails](../tests/probes/probe.rb) and
[Go](../tests/probes/main.go) drivers and the [lost update test](../tests/probes/check.py).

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
  every trial. See the [service driver](../tests/services/race_driver.py).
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
