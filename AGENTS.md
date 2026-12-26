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

## Keep CI runs focused

- Run the relevant checks locally first. When local verification is sufficient,
  keep it local. Do not push individual commits just to trigger CI.
- Keep commits focused and push them together when the change is ready for
  review. Let the latest PR run finish and fix failures before merging.
- Avoid rerunning the same checks on an unchanged revision or immediately
  after merging the tested tree. Rerun only failed jobs for transient errors.
  Use a manual run when the change still needs full CI coverage.
