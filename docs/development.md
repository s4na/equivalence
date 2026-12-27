# Development

**English** · [日本語](development.ja.md) · [Guides](README.md) · [Overview](../README.md)

Run a focused regression test and the relevant offline checks locally.
Keep related code, tests and guides in one PR. Push the reviewed commits
together. Use a draft while the change is still in progress.

[CI](../.github/workflows/ci.yml) checks the latest revision of each PR ready
for review. Changes limited to the README pairs, Markdown in `docs/`, `AGENTS.md` and `PLAN.md`
only run the [README checks](../.github/workflows/readmes.yml). Other changes
run both workflows in parallel. Merging does not trigger another run.

The unit and integration tests share one installation. The catalog and
race tests share a disposable service stack. Three jobs run all five MySQL
probe groups. Each invocation creates fresh databases. If a runner fails
temporarily, retry only the failed jobs.

Use **Actions → CI → Run workflow** for a full manual check. To reproduce
a failure locally, select the relevant commands below.

```sh
python -m pip install -e '.[visual]' ruff==0.17.8
bundle install
go install github.com/rhysd/actionlint/cmd/actionlint@v1.7.12
make lint
make test
make mutations
bundle exec make integration
```

The main CI jobs use Python 3.11, Go 1.26 and Ruby 4.0. Put the Go binary directory on
PATH for actionlint. Integration tests use Rack and Go's ServeMux in process,
without listening on a port. They check expected responses and generated
boundary cases, then alter the price, limit, error status and error body in
temporary copies. Each counterexample must reproduce on both request stacks.
They also check a Ruby runtime override and an unsupported Go side effect.
The [dispatch test](../tests/integration/test_dispatch.py) changes the source
after capture. Separate CI jobs check [real test deliveries](delivery.md),
including a [MySQL recording](../tests/probes/receipts.py), and
[recovery after a forced stop](batches.md).

## Check whether tests catch a specific defect

Each [mutation suite](../tests/mutations) names tests and changes one source
fragment per trial in a private copy. For a focused run, select suites by
file name without `.toml`. Use `--workers 1` to run one trial at a time.
The default is three workers. For example, check that the tests detect
missing handlers and mistakes in the mutation runner itself.

```sh
python scripts/check_mutations.py --workers 1 shifter_coverage mutation_runner
```

The unchanged tests must pass first. In the TOML `tests` list, use a module
name to run its tests or a full ID such as `test_sample.Sample.test_value`
to require that specific method. Removing a named method fails the baseline,
even if other tests remain. Select each test once.

- `killed` means the same tests ran in the same order and an assertion failed.
- `survived` means the tests passed with the change.
- `invalid` means the trial lacks usable evidence. Examples include a missing
  or repeated source fragment, a module that never loaded from the copy, a
  different test list, a skip, a crash or a timeout.

Exit 0 requires every listed change to be killed. A failed baseline,
survivor or invalid trial exits nonzero. The `mutation_runner` suite changes
a copy of `scripts.check_mutations`. The unchanged parent checks the results.
These checks cover only the declared defects and test IDs.

`make mutations` runs all suites. CI splits the sorted file names between
`python scripts/check_mutations.py --shard 1` and
`python scripts/check_mutations.py --shard 2` in alternating order.

Before splitting the work, a full run checks the suite names and the number
of test selectors and mutations against [the inventory](../tests/mutation_inventory.toml).
Update the corresponding row when intentionally changing those counts.
This catches a deleted suite even when the other shard would have run it.
Selecting suites by name skips the inventory check. Counts alone cannot
detect a replacement that keeps both numbers unchanged.

## Module size and dependencies

From the repository root, inspect the report before and after a change.
Use Python 3.11 or later and a locally available Git revision for `BASE`
(default `origin/main`). The [checker](../scripts/module_checks) reads UTF-8
Python files under `src/equivalence`, including untracked files in the
working tree. It parses both trees without importing the measured modules
or checking out the base. It rejects symlinks in this directory.

```sh
make report-modules
make lint-modules BASE=origin/main
```

Use the module name from the report to see its file, direct imports and
direct callers. Each reachable count follows imports in one direction,
counting each module once and excluding the starting module. JSON includes
all reachable names and function sizes. An unknown name is an error.
The base comparison always checks all modules.

```sh
make report-modules FOCUS=equivalence.rails_trace
python -B -E -S -m scripts.module_checks --focus equivalence.rails_trace --json
```

The report lists every module, all exceeded limits and all import edges that
belong to a cycle. Look at the callers before changing a shared interface.

- `lines` counts physical file lines, including comments and blanks.
  `longest` counts the lines from the first decorator or function header to
  the end of the longest function or method. Nested definitions also count
  toward their enclosing function. For repeated definitions with the same
  qualified name, the largest one counts.
- `out` and `in` count distinct internal modules imported by this module
  and importing it, respectively. Explicit imports inside functions and
  conditional blocks count too. For a package member the checker prefers a
  matching submodule. It skips self-imports, implicit package loading and
  dynamic imports. These edges describe source references only.
- `groups` counts connected groups of top-level functions and classes.
  Reading another definition's name connects the two in either direction.
  Shadowing may join unrelated groups and shared data may go unnoticed.
  Use this estimate and `in` to guide review. Neither determines the result.

`make lint` includes the module check. It fails if a file grows beyond **500**
lines, a function beyond **100** lines or `out` beyond **8**. It also fails
on further increases above a limit or newly cyclic edges. Comparison uses
module and qualified function names, so moves and renames count as additions.
Unchanged or improving measurements pass. PRs compare with the base commit
and manual CI runs compare with the first parent.

Both Make targets exit zero on success and nonzero on failure. For separate
exit codes run `python -B -E -S -m scripts.module_checks --base origin/main`.
It returns 1 for regressions and 2 for input errors such as a missing
revision or a syntax error. Without `--base` it prints the report.

## Ruby and Rails compatibility

CI pairs each [maintained Ruby series](https://www.ruby-lang.org/en/downloads/branches/)
(3.3, 3.4, 4.0 and 4.1) with both [Rails series receiving security fixes](https://rubyonrails.org/maintenance)
([8.0.5.2](../gemfiles/rails_8_0.gemfile) and [8.1.4.1](../gemfiles/rails_8_1.gemfile)).
After installing the Python package, select a Ruby on your PATH and run
the following from the repository root with Bundler 4.0.20.

```sh
make ruby-compat
```

This checks offline Prism parsing and installs the two locked test bundles.
Each runs real Rails requests against in-memory SQLite. The checks cover
path and query precedence, conversion, SQL binds, commit, rollback, early
rejection and the JSON response. They also verify that both launchers can
start an 8.0 app from an 8.1 bundle. Only the 8.0 test bundle pins `json`
to 2.x because its encoder uses an option removed in 3.x.
The separate [store demo](../demo/README.md) exercises MySQL, Redis and
OpenSearch on Ruby 4.0 and Rails 8.1.

Each pairing checks Rails callback dispatch and Active Support notifications.
CI separately runs the [queue and component checks](rails.md) on Ruby 4.0
and Rails 8.1. The `recovery` shard of the [MySQL probes](../tests/probes/check.py)
checks [batch resumption](batches.md) with different page sizes, a missing
partial page, repeated work and a write that bypasses an after-commit callback.

## Proofs

With Lean 4.22.0 on PATH (see [lean-toolchain](../lean-toolchain)), run
`make lean` to check the [expressions produced by the model](../scripts/check_lean.py).
The CLI runs without Lean. The checks cover

- [Signed wrapping](../proofs/SignedWrap.lean) for every integer result of
  addition, subtraction, multiplication and division at 8, 16, 32 and 64 bits.
- Integer addition, subtraction, multiplication, six comparisons and
  Boolean conjunction and disjunction on symbolic inputs.
- [Division and remainder](../proofs/Division.lean) with Ruby's floor division
  and Go's truncation toward zero. CI applies the general lemmas to the
  generated expressions for divisors 1, −1, 3 and −3 and any integer dividend.
- [Interval bounds](../proofs/Bounds.lean) for addition, subtraction and
  multiplication. CI checks generated expressions both within the signed
  range and across overflow boundaries at each supported width.
- The [joint outcome criterion](../proofs/JointOutcome.lean). Given complete
  observations, a trial conflicts exactly when every serial order disagrees
  on at least one observation. CI also checks that the recorder generates
  every permutation twice for two and three jobs.
- [Scoring](../proofs/Scoring.lean) for arbitrary labeled lists. The six
  outcomes partition the rows, the denominators count the intended
  populations and masking predictions as unknown cannot increase recall.
- [Batch recovery](../proofs/Recovery.lean) for faithful lists of committed keys.
  Each expected key occurs once across interruption and resumption. No other
  key occurs and replay adds nothing. CI checks the Python rule on 136 examples.
- [Runtime evidence](../proofs/RuntimeEvidence.lean) for dynamic sites, delivery
  counts and interrupted writes. A site requires an observation. An excess
  receipt persists as more arrive. After a verified cut, exactly-once recovery
  must process the pending key once on resume. CI checks the Python decisions
  against Lean on 180 examples.
- [Delayed cache fills](../proofs/CacheSchedule.lean) for one reader, one commit
  and one or more invalidations. A stale fill survives exactly when a cold
  reader samples before commit and fills after the last deletion. Z3 generates
  32 cold and warm schedules with zero or one retry. Lean checks all three
  final slot observations per schedule. Run the independent model with
  `quint test proofs/CacheSchedules.qnt --backend=typescript` (Quint 0.35.1).

The proofs assume correct observations. Parsing, driver behavior, scheduling
and whole applications remain outside the model.

## Contributions

Update both translations of a README or guide in the same PR.
Run `make lint-readmes BASE=origin/main` to check paired changes, language
links, examples and repository links. Review both versions for meaning.

Use only synthetic examples in public contributions. See [AGENTS.md](../AGENTS.md)
for the publication rules. The code is distributed under the [MIT License](../LICENSE).
