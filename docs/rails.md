# Check Rails behavior that a response can hide

**English** · [日本語](rails.ja.md) · [Guides](README.md) · [Overview](../README.md)

## Find features to exercise

Run from the repository root with Equivalence installed. Choose a new output file.

```sh
equiv rails-surface --root tests/apps/rails --json reports/surface.json
```

This local, read-only scan uses file locations and Ruby syntax, including
Ruby fragments in ERB views. It never boots the app or evaluates templates.
If an ordinary Ruby file fails to parse, the scanner can use Ruby with
Prism to locate anonymous block arguments (`&`). Unresolved files stay in
`gaps`, including when the optional Ruby interpreter is unavailable.
In `surfaces`, each group has a `review` prompt and `evidence` with file, line
and signal. For example, when you find an enqueue call, test both commit
and rollback. A matching name can belong to an unrelated method.
Check `unobserved` too. It lists the remaining review prompts. A gem or
initializer can enable a feature without a recognizable call in your app.

Exit 0 means the bounded inventory finished. Exit 2 indicates `gaps`,
`truncated` or no files. Review dynamic calls and skipped files. Limits
include 4,096 files, 4 MiB per source, 32 MiB total and 40 examples per group.
Even a complete inventory can miss behavior. Consult the [Rails 8.0 guides](https://guides.rubyonrails.org/v8.0/)
and the [current guide index](https://guides.rubyonrails.org/) for the features in your app.

## Identify dynamic targets

After the [follow example](follow.md), use the same source tree and a new output path.

```sh
equiv rails-surface --root tests/apps/rails --dispatch reports/trial/report.json --json reports/dispatch.json
```

The small example reports zero dynamic sites. The [integration test](../tests/integration/test_dispatch.py)
adds a call with two targets and one unused call. Use `report.json`, `rails.json`
or a [recording](record.md) with Rails traces. Compare `dynamic_sites` with
`dispatch.targets` for the receiver, method or constant and number of observations.
Each site counts once, even if different inputs reached different methods.
For an inherited method the receiver can include its defining module in
parentheses. Methods from anonymous modules or a single object's singleton
class leave a gap when the owner has no stable name. These labels help explain
behavior. They do not have to match Go names.

The probe uses Ruby TracePoint and Prism for selected calls in Ruby files,
including `public_send`, simple `send` and `__send__` operands, `method_missing`,
methods defined with `define_method` or `define_singleton_method`, `const_get`,
`constantize` and `safe_constantize`. A trace needs a unique location, matching
signal and file digest. When Ruby reports a relative file name, the probe
uses the absolute path from the loaded frame. If it cannot verify that path,
the site stays unresolved. Keep sources unchanged while loading and tracing.
Unvisited sites, ambiguous lines, stale traces and runtime code evaluation
leave gaps (exit 2). Ruby overrides of `public_send` and `const_get` also
leave gaps because the override can redirect the call.
A dynamic site seen on a different thread or fiber
also leaves the trace incomplete. Wait for all work to finish inside the
capture. An observation covers only the inputs exercised.

## Observe one operation

Use a disposable, trusted test app with synthetic data. Isolate its databases,
queues, storage and network destinations. Keep reports private. They can
include paths, method names, SQL, job arguments and secrets.

[`equiv follow`](follow.md) records the Rails side of each GET automatically.
In the execution details, inspect `callbacks.events` for the target, chain
and dispatch order (`before`, `around`, `after`, `halt`). At each callback,
`after_sql` counts SQL statements already recorded. A driver that records
queue acceptance also gets `after_jobs`, the number accepted so far.
An `around` entry marks dispatch. Check the resulting changes separately.
Collection filters use `association` and the `add` or `remove` chain.
Blocks registered on a transaction use the `ActiveRecord::Transaction`
target. Look for dispatch at commit or rollback, including an outer commit
after a nested transaction. Only dispatch inside the capture is visible.

`notifications.events` records [Active Support events](https://guides.rubyonrails.org/active_support_instrumentation.html)
using fixed labels and fingerprints of selected fields. The fingerprints
omit message bodies. Matching them cannot establish matching content.
Check `complete` and `gaps`. Missing, failed, unknown or cross-thread events
can leave the comparison `unknown`. An `external_effect` gap means the app
reported an operation such as delivery or enqueue. Verify its outcome in
the destination. `flows` retains differences found in other layers.
For Action Mailer, [record receiver evidence](record.md#check-deliveries-in-the-same-case).

## Attach Rails evidence to a driver

For a [recording driver](record.md), load the [SQL probe](../src/equivalence/native/mysql/active_record.rb)
and [Rails probe](../src/equivalence/native/rails_trace.rb) after boot. Wrap
one synchronous request or worker operation. The block returns the usual
reply hash and receives the SQL trace for marking queue acceptance.

```ruby
def observed_reply
  (reply, rails), sql, enqueues = Equivalence::SQLTrace.capture(enqueues: true) do |sql_trace|
    Equivalence::RailsTrace.capture(sql_trace) { yield sql_trace }
  end
  reply.merge(rails:, sql:, enqueues:)
end
```

The recorder stores each report in `rails`, keyed by `request` or a zero-based
job index. A driver may omit this evidence. Check the [job protocol](jobs.md) for
the required reply fields and publication markers.

## Exercise Sidekiq and Solid Queue

Use a dedicated test process with one producer and no competing consumers.
[QueueTrace](../src/equivalence/native/queue_trace.rb) temporarily wraps the
Active Job adapter. Inside the block above, use
`result, jobs = Equivalence::QueueTrace.capture(sql_trace) { ... }`
around the entire transaction and include `jobs` in the reply. The probe
marks acceptance for you. Each descriptor contains the local provider ID,
job class, queue, serialized arguments and UTC schedule or null. Treat
`nil` jobs as incomplete. Bulk enqueue and direct Sidekiq calls are outside
this individual Active Job capture.

[QueueWorker](../src/equivalence/native/queue_worker.rb) consumes real work.
In Rails test mode, promote due jobs first, then call
`Equivalence::QueueWorker.perform(job)` with the recorded descriptor.
The helper checks the next ready job before execution. It uses Solid Queue
claims or a private Sidekiq 8 processor API. Recheck it on upgrades.

## Reproduce the checks

Use Ruby 4.0 and the [development setup](development.md). For the queue
check, set `REDIS_URL` to a fresh, isolated Redis database on
`redis://127.0.0.1:PORT/0`. The poller processes the entire schedule set.

```sh
(
  export BUNDLE_GEMFILE=gemfiles/queues.gemfile BUNDLE_FROZEN=true
  bundle install
  bundle exec ruby tests/queues/components.rb
  bundle exec ruby tests/queues/check.rb
)
```

The [queue test](../tests/queues/check.rb) exercises abort, rollback,
scheduled delivery and retry with Redis and in-memory SQLite. The
[component test](../tests/queues/components.rb) checks test mail delivery,
mailbox processing, disk upload, download and deletion, test broadcasts
and rich text rendering through Action View. Browser behavior, live network
delivery, production schedules and other processes need separate observations.
