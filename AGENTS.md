# Public repository rules

This repository is open source. Treat every tracked file, commit, branch name,
issue, pull request, review comment and attachment as public.

See the [development plan](PLAN.md) for priorities and completion criteria.
The [public project evaluations](PLAN.md#公開プロダクトでの検証) distinguish
static findings from runtime comparisons.
See the [intermediate state model](PLAN.md#処理の途中を-lean-でどう表すか)
for the alternatives tested and the limits of the proposed comparison.

- Keep private project content and personal information out of this repository.
  Never copy application code, internal names, business rules, schemas, real
  routes, tickets, hostnames, URLs, credentials, identifiers, local paths,
  personal names, email addresses or other identifying details from a project
  being analyzed.
- Only `PLAN.md` may name evaluated public projects and link to
  the upstream revisions studied. Limit results there to the scope of the
  evaluation and aggregate counts. All private project details stay private.
- Write independent, synthetic examples and tests. Use reserved example domains
  when a domain is necessary. Do not publish real input, even after redaction.
- Keep checkouts, captured requests, database records, screenshots, traces,
  generated reports and diagnostic output outside version control. Never send
  them to external services. Do not include them in issue or PR discussions.
- Review the entire staged diff, file names, Git author and committer metadata,
  commit message and PR text for sensitive material before publishing. Use a
  non-identifying author and a non-deliverable or privacy-preserving email.
  Stop before pushing if provenance or disclosure is in doubt.
- Keep source analysis local and read-only. Do not execute applications as
  part of discovery. Make network activity explicit and opt-in.
- Test with synthetic inputs using the commands in README.md. Report unsupported
  behavior as unknown. Never count missing evidence as an equivalence proof.

## Maintain the guides

- Keep the root READMEs near 40 lines. Explain the purpose
  in everyday language a ten-year-old could follow, then give one copyable
  example, the expected result and links to the next task. Keep the demo
  READMEs focused on starting, trying and stopping the store.
- Put detailed instructions, options, assumptions and limitations in the
  relevant [English guide](docs/README.md) and [Japanese guide](docs/README.ja.md).
  Document each procedure once. Link each README to its guide index and
  list each guide in the matching language. Update incoming links when
  a page or heading moves.
- When you change commands, output, supported behavior, dependencies or test
  procedures, update the affected guides in the same PR. Check both languages
  for equivalent meaning, prerequisites, exit codes and safety notes. Re-run
  changed examples on synthetic data and check their output.
- Pair each English Markdown file in `docs/` with a sibling `.ja.md` file.
  Update or remove both together. Link the translations both ways and keep
  shell, Python and JSON examples identical. The same rules apply to the
  root and demo README pairs. Use inline relative links and ATX headings.
- Run `make lint-readmes BASE=origin/main` before publishing. It checks paired
  edits, links, headings and examples offline. Review translations and
  instructions by hand as well.
- When a Ruby or Rails series ships or leaves security maintenance, check the
  [upstream support lists](docs/development.md#ruby-and-rails-compatibility).
  Keep the CI matrix, setup action, locked test bundles, `make ruby-compat`
  and both guides in sync. Verify each pairing before changing support claims.
- Check [Rails guide topics](https://guides.rubyonrails.org/) and notification
  names when updating Rails support. Keep feature prompts, runtime probes,
  fixtures and the [Rails guide](docs/rails.md) aligned. A missing source
  signal cannot rule out a feature enabled by a gem or configuration.

## Keep CI runs focused

- Keep local checks small. Run a focused regression test for the changed
  contract and the relevant offline linters. Use GitHub Actions for the
  full test suite, compatibility matrix, service stacks and proofs. Run a
  larger local check only to reproduce a failure or cover a gap in CI.
- Group related implementation, tests and guide updates in one reviewable
  PR. Keep commits focused. Finish the local review before pushing the batch.
  Use a draft for work in progress. Wait for the latest checks and review
  before merging. Keep unrelated changes separate.
- Avoid rerunning the same checks on an unchanged revision or immediately
  after merging the tested tree. Rerun only failed jobs for transient errors.
  Use a manual run when the change still needs full CI coverage.

## Keep modules small and focused

- Start with the behavior to preserve and the smallest useful contract.
  Judge alternatives by correctness, verification cost and the amount of
  code a contributor must understand. Time already spent on an approach is
  no reason to keep it.
- Give each module one responsibility. Keep data and behavior that change
  together close, pass explicit inputs across boundaries and keep dependencies
  pointing in one direction. A reader should be able to change and test a
  feature without loading the entire project into context.
- Test a module's contract on its own, then check its integration. When an
  interface changes, verify its callers. Keep domain logic out of the CLI.
- Run `make lint-modules BASE=origin/main` before publishing. Use
  `make report-modules` to identify large or tightly coupled areas. Compare
  measurements before and after a refactor and explain remaining tradeoffs.
  The metrics are signals for review. Avoid cosmetic file splits, forwarding
  layers and blanket exceptions just to lower a score.
- Use `make report-modules FOCUS=equivalence.rails_trace` with the relevant
  module name. Read its file and direct contracts first. Follow related
  imports and callers as needed to verify the change.
