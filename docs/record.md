# Compare MySQL, Redis and OpenSearch calls

**English** · [日本語](record.ja.md) · [Guides](README.md) · [Overview](../README.md)

- [Record MySQL effects](#record-mysql-effects)
- [Connect a test application](#connect-a-test-application)
- [Compare HTTP and stored rows without a SQL probe](#compare-http-and-stored-rows-without-a-sql-probe)
- [Generate requests from field domains](#generate-requests-from-field-domains)
- [Find dependencies using a disposable MySQL clone](#find-dependencies-using-a-disposable-mysql-clone)
- [Observe Redis and OpenSearch traffic](#observe-redis-and-opensearch-traffic)
- [Compare service order and check coverage](#compare-service-order-and-check-coverage)
- [Evaluate known differences](#evaluate-known-differences)

## Record MySQL effects

A successful response can hide a rolled-back update. `equiv record` checks
the rows visible from a separate MySQL connection before and after **each
request**. It also records SQL in execution order, including locks and
transaction boundaries. `equiv flows` compares two recordings offline.

To try it, install the package and start the [demo services](../demo/README.md), then run
the [independent check](../tests/probes/check.py). It creates temporary databases
and users for two small apps with their own routes, tables and handlers. The
check covers rollback, an extra lock, reordered filters and two counts that
happen to agree until one row changes. It also changes one side at a time
in Rails and Go, scoring 146 labeled observations across 33 cases including
deferred jobs and standalone batches. A separate trial drops evidence.

```sh
python tests/probes/check.py
```

### Connect a test application

1. Prepare isolated copies of the same synthetic data. Use MySQL 8, InnoDB,
   primary keys, simple identifiers and at most 10,000 rows per table. The
   reader needs SELECT access to all tables. Keep other writers and schema
   changes out of the test. Report queued jobs with `--worker` or wait for background work to finish.
2. Write a trusted driver that reads one JSON request per line, runs it and
   flushes one JSON response per line on stdout. Each reply needs `http`
   with `status` and `body`, and an ordered `sql` array of `{"sql":"…","args":[]}`
   entries. Report gaps under `issues` by layer. See the [Rails driver](../tests/probes/probe.rb)
   for `Equivalence::SQLTrace.capture` and the [Go driver](../tests/probes/main.go)
   for `sqltrace.Wrap` and `Capture`. Run synchronously in an isolated process.
   Propagate the captured context to all Go database calls.
3. Create `cases.json`, for example `{"counts":{"method":"GET","path":"/counts/7"}}`.
   The following template uses your driver and MySQL client configuration.
   Commands run directly, without shell expansion. Keep credentials out of
   arguments and keep recordings private. Choose a new output file each time.

```sh
equiv record --requests cases.json --driver './test-driver' \
  --database 'mysql -BNr sample' \
  --variant './test-driver --fixture changed' 'mysql -BNr changed' \
  --out reports/left.json
```

Repeat for the other implementation using `reports/right.json` and separate
databases with the same starting rows and changes.

```sh
equiv flows --left reports/left.json --right reports/right.json \
  --html reports/comparison.html
```

Use `--variant` on read-only GETs to vary **one cell or one row's presence**
per copy. Point each driver and reader at the same copy. Omit the option
for writes. The recorder runs the GET twice per fixture to check stability.
Each entry in `sources` retains every observed layer, including optional
`params`, `redis`, `search`, `assembly` and `links` objects. Inspect
`paths` for affected HTTP fields and `influence` for changes by layer.

The [SQL parser](../src/equivalence/sql.py) normalizes aliases and supported
pure `AND` predicates. It distinguishes positional sorting from bound
constants and keeps UPDATE modifiers and targets. `order` retains reads in
transactions and after locks, even when the [store adapter](../demo/store_sql.py)
groups repeated reads. Different query strategies can produce a SQL
difference despite identical responses and saved rows.

Compare records from the same request, MySQL projection and starting rows.
A confirmed difference takes precedence over a gap in another layer or
trial. For example, an unmatched trial leaves `sources` uncertain while
a 200 versus 404 response still counts as `different`. In the absence of
a difference, gaps yield `unknown`. Invalid input or failed collection
exits with code 2. Keep all artifacts private, including cache values,
job arguments, query results and snapshots.

### Check deliveries in the same case

Add `--deliveries expected.json` to both `record --requests` or both
`record --batches` commands. Omit `--variant` and `--explore`.
Map every case name to the [expected deliveries](delivery.md), for example
`{"counts":[]}` to require silence. Use a new output path per recording.

Each case starts fresh processes and isolated receivers. Follow the
[driver protocol](delivery.md#connect-a-driver). Send both controls once
from the initial driver before tracing. Include a top-level `delivery`
acknowledgement in **each** reply, including child jobs. Wait for the
sends before replying and drain queued work with a worker. The last reply
closes the window. Keep the driver and any worker on the same receivers.
The recording retains fingerprints and counts. Treat all recordings as private.

Add `--require-layer delivery` to `flows`. Both commands return 1 for a
confirmed delivery violation and 2 for incomplete evidence without a known
difference. A verified SMTP match can account for Action Mailer notifications
only when processing and delivery counts agree with receipts for the case.
Other effects, failures and disabled deliveries still need review. See the
[end-to-end check](../tests/probes/receipts.py) for identical HTTP responses
with matching, missing and late mail.

### Compare HTTP and stored rows without a SQL probe

Use the `http+state` profile with an independent reader, including for SQLite.
Read every row in the selected tables before the request and again after
the transaction ends. Use stable row keys and include empty tables as `{}`.
The [SQLite test](../tests/integration/test_snapshot_cli.py) shows a rollback
that leaves the HTTP response unchanged.

```python
from equivalence.snapshots import evidence

scope = {"bins": ["units"]}
before = {"bins": {"a": {"units": 4}}}
after = {"bins": {"a": {"units": 3}}}
cases = {
    "reserve": {
        **evidence(scope, before, after),
        "request": {"method": "POST", "path": "/reserve", "body": {"units": 1}},
        "selection": "full-body-v1",
        "http": {"status": 204, "body": None},
    }
}
```

Serialize each application's `cases` as JSON and compare the files with
`equiv flows --left reports/left.json --right reports/right.json`. Use
the same request, starting rows, tables and columns. If selecting response
fields or headers, give that selection the same versioned name on both sides.
Optional `http.headers` values are strings or ordered lists of strings.
Header names are case-insensitive. A different selection or starting
fingerprint yields `unknown`. Record missing observations in `issues` by layer.
The adapter is responsible for complete reads and consistent projections.
Equal final rows cannot establish that no writes occurred. SQL, execution
order, caches and jobs require separate evidence.

### Generate requests from field domains

Save this specification as `domains.json`. Use a fresh output path.

```json
{
  "request": {"method": "GET", "path": "/counts/{group}"},
  "path": {"group": {"type": "integer", "min": 1, "max": 9, "value": 7}},
  "query": {"active": {"type": "integer", "min": 0, "max": 1, "value": 1}},
  "max_cases": 16
}
```

```sh
equiv generate --spec domains.json --out cases.json
```

Use the same cases for both recordings. The generator covers a baseline,
individual changes and then pairs of fields within the budget. It includes
integer edges and adjacent values, invalid values, omissions, repeated
query keys in both orders and JSON nulls. Use `integer`, `boolean`,
`string` or `enum` (with string `values`) in `path`, `query` or flat
`body`. The driver receives JSON body text as `data`. Specify up to 32
fields. The default budget is 256 cases, up to 4,096. It must fit all
single-field changes. This does not exhaust all combinations.

```sh
equiv flows --left reports/left.json --right reports/right.json \
  --baseline "0000 baseline" --html reports/inputs.html
```

The HTML and JSON reports show which paths changed within each app
relative to that case, including query arguments and response fields.
Use identical starting data and reset caches for each request. These
observations help explain the comparison and do not establish causation.

### Find dependencies using a disposable MySQL clone

For read-only GETs, `--explore` can replace hand-built variants. Give it a
separately named, disposable copy of the test database. Use identical schemas
and rows, no triggers or concurrent writers, read-only app connections and
UPDATE access **only on the selected clone columns** for the recorder.
In `counts.json`, include only requests expected to depend on the count.

```sh
equiv record --requests counts.json --driver ./test-driver \
  --database "mysql -BNr sample" \
  --explore "./test-driver --fixture trial" "mysql -BNr trial" \
  --column visits.active --max-trials 8 --require-source /body/count \
  --out reports/sources.json
```

The recorder checks table and column metadata, primary keys, rows and an
unchanged control run. It rotates through the selected non-key integer or
text fields, edits one cell per trial, then restores and verifies the rows.
The default is 16 trials, at most 128. Discard the clone after an interruption.
Only the tested values provide evidence. Repeat `--require-source` to flag
an HTTP JSON pointer as unknown when none of the trials changes it.

### Observe Redis and OpenSearch traffic

Configure the application's clients to use `EQUIV_REDIS_URL` and
`EQUIV_SEARCH_URL` supplied to the driver and worker. The recorder starts
temporary loopback relays. The following ports belong to isolated test
services on the same host. See the [catalog driver](../tests/services/wire_driver.py).

```sh
equiv record --requests search.json --driver ./test-driver \
  --database "mysql -BNr sample" --redis-port 16379 --search-port 19200 \
  --out reports/services.json
```

Use one distinct port per service per fixture, in baseline then trial order.
The [relays](../src/equivalence/services.py) compare supported Redis data
commands, arguments, expiration and replies, and JSON OpenSearch requests
and results excluding top-level `took`. Use serial calls, plain unauthenticated
local services and uncompressed JSON with a known request length. Frames
and bodies are limited to 4 MiB. Unsupported traffic, concurrent calls to
one service or no observed call to a configured service in a case leave gaps.
Keep service state deterministic across repeats.

### Compare service order and check coverage

If a cache entry is deleted before MySQL commits, another request can put
the old value back. Use `--timeline` with at least one service port to
distinguish this from deletion after commit. Keep each driver, worker and
relay in the same loopback network namespace. Use serial database calls.

```sh
equiv record --requests writes.json --driver ./test-driver \
  --database "mysql -BNr sample" --redis-port 16379 --timeline \
  --out reports/write-left.json
```

The bundled Rails and Go SQL probes acknowledge each statement through
`EQUIV_SQL_EVENTS`. A [custom driver](../tests/services/update_driver.py)
opens a new TCP connection to that loopback address after each statement,
sends `SQL 0\n`, `SQL 1\n` and so on, and waits for `OK\n` before continuing.
Start at zero for each request and each job. The timeline interleaves SQL,
Redis and search calls by position. Worker sequences appear under `jobs`.
Missing markers and observed overlaps leave the order unknown. This
protocol cannot reconstruct concurrent database calls or unreported work.

Record the other implementation with the same inputs and independent data.
Require every layer you rely on, even if both drivers might omit it.

```sh
equiv flows --left reports/write-left.json --right reports/write-right.json \
  --require-layer redis --require-layer timeline \
  --html reports/writes.html --json reports/writes.json
```

For mixed cases, `--requirements file.json` accepts a map such as
`{"write":["redis","timeline"],"listing":["search"]}`. Missing cases and
required observations become `unknown`. The report lists unrecorded layers,
including optional ones. A confirmed difference still takes precedence.

The separate `impact` field helps prioritize review. `behavior` includes
responses, saved data, external service interactions, ordering, job and
fixture differences. `implementation` flags changes confined to internal
projections or SELECT statements with matching observed effects. A changed
filter can still be a defect. Check more inputs and fixtures. Both kinds of
difference retain `different` and exit code 1.

### Evaluate known differences

Label test cases independently of the tool. For an intentional change to
cache invalidation order, save the following as `labels.json`.

```json
{"write":{"http":"match","state":"match","timeline":"different"}}
```

```sh
equiv flows --left reports/write-left.json --right reports/write-right.json \
  --expected labels.json --json reports/scores.json
```

Include at least one label per case. Labels also require the corresponding
observations. Each labeled case and layer counts once. The report gives
precision, recall, false positive rate and the fraction unknown, with numerators and denominators
for each layer and overall. Unobserved positive cases count against recall.
False positive rate is FP / (FP + TN). An undefined rate is null.
Inspect `accuracy.mistakes` for missing observations
and incorrect verdicts. Confirmed differences and incorrect definitive
verdicts exit with code 1. Gaps alone exit with code 2.
