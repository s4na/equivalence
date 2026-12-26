# Find and exercise batches

**English** · [日本語](batches.ja.md) · [Guides](README.md) · [Overview](../README.md)

Run from the repository root. Choose new output files and keep them private.
Discovery and schedule comparison work offline. Replay runs your commands and
**writes to both databases**.

## Find candidates

Replace the two application directories with local checkouts.

```sh
equiv batch-inventory --left ./rails-app --right ./go-app \
  --environment production --json reports/pairs.json --batches reports/cases.json
```

Inspect the zero-based indexes in `pairs` against each side's `entries`.
Look for Active Job and Sidekiq workers, Rake tasks, recurring schedules
and Go handlers. Check `loops` for `find_each`, `find_in_batches` and
`in_batches`, including cursor and size options. Inspect [Rails callbacks](rails.md)
separately. A shared name, set of calls or set of database operations
can suggest a pair. Review the evidence before running anything.

Exit 2 means there are gaps, ambiguous or unpaired entries, no pairs or
no cases for a requested `--batches` file. Exit 0 means discovery finished.
Only unique pairs with a registered worker key get a template.
For an anonymous enqueue, the queue name alone is insufficient. A function
assigned to a Go field can supply evidence if its sole statement enqueues
the closure and the field matches both the Rails job and its direct call.
These candidates have no runnable template.
Fill in the arguments and check that both drivers handle each key before
using the file with [record --batches](jobs.md#compare-standalone-batches).

## Compare scheduled times

Save the JSON as `calendar.json`. The example covers leap day.

```json
{
  "start": "2024-02-28T00:00:00Z", "end": "2024-03-02T00:00:00Z",
  "kind": "recalculate", "args": {"bucket": 3},
  "left": {"schedule": "0 0 * * *", "zone": "Asia/Tokyo"},
  "right": {"schedule": "0 15 * * *", "zone": "UTC"}
}
```

```sh
equiv batch-calendar --spec calendar.json --json reports/window.json \
  --batches reports/dates.json
```

The three shared instants are 15:00 UTC on February 28, February 29 and
March 1. The optional cases file uses the union of times. Each driver must
use `args.as_of` as its reference time. No scheduler runs or clock changes.

- Include the UTC start and exclude the end. Use at most 400 days
  and 1,024 occurrences per side. Choose an installed IANA zone.
- Use five numeric cron fields, lists, ranges, steps on ranges or
  wildcards, Sunday 0 or 7, and `L` for the last day of a month.
  Leave day of month or weekday unrestricted. Daily forms such as
  `every day at 08:15` and `every day at 2am` also work.
- If a local time disappears, specify `"gap": "skip"`. If it occurs
  twice, choose `"fold": "first"`, `"second"` or `"both"` on that side.
  Unresolved times, unsupported syntax and two empty schedules give `unknown`.

## Check resumption and redelivery

Use two isolated, disposable MySQL databases with identical synthetic data
and trusted [job drivers](jobs.md). Replace the driver and database commands
below. Save this input as `replay.json`.

```json
{
  "batch": {"kind": "activate-pending", "args": {"group": 7}},
  "table": "deliveries", "keys": [3, 5, 8, 9, 11, 16, 20],
  "set": {"active": 1}, "stop_after": 2
}
```

```sh
equiv batch-replay --spec replay.json \
  --left './rails-driver' 'mysql -BNr left_test' \
  --right './go-driver' 'mysql -BNr right_test' --json reports/replay.json
```

Choose 2 to 10,000 distinct pending rows with a single integer or string
primary key. Each row must exist and still need the requested change.
Each side gets three fresh driver processes with the same root job ID and
arguments on its own database. Use the normal job protocol, one attempt per
delivery. Report committed keys in nonempty pages in the root `result`.

1. On the first delivery the top-level `stop_after` asks the driver to stop
   after that many committed keys. Return `failed`, for example with
   `"result":{"pages":[[3,5]]}`.
2. Resume without `stop_after`. Finish the remaining rows and return `completed`.
3. On redelivery return `completed` with `"result":{"pages":[]}`. Publish no
   children and leave the database unchanged.

An independent reader checks the rows after each job. The root must account
for each requested key once, even if both implementations miss the same row.
Compare changes at each stage, children and other result fields. Page sizes
and SQL spelling may differ. The default stop is cooperative.
See the [executable example](../tests/probes/check.py) and [proof assumptions](development.md#proofs).

For calendar and replay, exit 0 means `match`, 1 means `different` and
2 means `unknown` or invalid input. A confirmed difference survives later gaps.

## Kill the worker before commit

Add `"crash": true` to the top level of `replay.json` and choose a new report
path for the same command. **The verifier sends SIGKILL to each first driver.**
Use POSIX and disposable, single-process workers launched directly. Avoid
shell wrappers, container launchers, shared queues and other writers. Limit
the interrupted step to local MySQL work. Keep reports private because the
probe reads uncommitted values.

On the first delivery only, the driver receives `crash` and `stop_after`.
Commit the requested number of keys. Update the next key in a transaction
and keep it open. Write one JSON line to stdout, flush and wait for input.
Echo the token and job ID, include the worker's own numeric PID and use
the committed pages and pending key from this run. For example, after two
commits the checkpoint might look like this.

```json
{"checkpoint":"before_commit","token":"request-token","id":"job-id","pid":1234,"pages":[[3,5]],"pending":8}
```

The verifier checks the worker identity and uses separate connections to
read committed rows and witness one extra target row with `READ UNCOMMITTED`.
It kills only its own child, checks the exit signal and reads the committed
rows again. Inspect `runs.interrupt.crash` for the signal, visible changes
and pending write. The next two deliveries use the normal protocol.

A missing checkpoint or unobserved pending write leaves the result
`unknown`. A lost commit, duplicate delivery or unexpected committed key
is a difference. A forced stop has no completion reply. This check cannot
verify unreported work, external deliveries or crashes at every instruction.
See the [Rails](../tests/probes/probe.rb) and [Go](../tests/probes/main.go)
examples exercised with `--host-drivers --shard crash`.
