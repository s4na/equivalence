# Development

**English** · [日本語](development.ja.md) · [Guides](README.md) · [Overview](../README.md)

Run the relevant checks locally and push related commits together.
[CI](../.github/workflows/ci.yml) checks the latest revision of each PR ready
for review. Changes limited to the README pairs, Markdown in `docs/`, `AGENTS.md` and `PLAN.md`
only run the [README checks](../.github/workflows/readmes.yml). Other changes
run both workflows in parallel. Merging does not trigger another run. Use
**Actions → CI → Run workflow** when a revision needs a full check.

```sh
python -m pip install -e '.[visual]' ruff==0.17.8
bundle install
go install github.com/rhysd/actionlint/cmd/actionlint@v1.7.12
make lint
make test
make mutations
bundle exec make integration
```

CI uses Python 3.11, Go 1.26 and Ruby 4.0. Put the Go binary directory on
PATH for actionlint. Integration tests use Rack and Go's ServeMux in process,
without listening on a port. They check expected responses and generated
boundary cases, then alter the price, limit, error status and error body in
temporary copies. Each counterexample must reproduce on both request stacks.
They also check a Ruby runtime override and an unsupported Go side effect.

`make mutations` runs the [route, source audit, Rails, batch, concurrency, service and arithmetic suites](../tests/mutations) on a clean
copy, then changes one expression per run. CI requires an assertion failure
for every listed change. A stale mutation site, crash, skip or timeout fails
the check. These cases cover selected regressions.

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
- [Delayed cache fills](../proofs/CacheSchedule.lean) for one reader, one commit
  and one or more invalidations. A stale fill survives exactly when a cold
  reader samples before commit and fills after the last deletion. Z3 generates
  32 cold and warm schedules with zero or one retry. Lean checks all three
  final slot observations per schedule. Run the independent model with
  `quint test proofs/CacheSchedules.qnt --backend=typescript` (Quint 0.35.1).

The proofs assume correct observations. Parsing, driver behavior, scheduling
and whole applications remain outside the model.

Update both translations of a README or guide in the same PR.
Run `make lint-readmes BASE=origin/main` to check paired changes, language
links, examples and repository links. Review both versions for meaning.

Use only synthetic examples in public contributions. See [AGENTS.md](../AGENTS.md)
for the publication rules. The code is distributed under the [MIT License](../LICENSE).
