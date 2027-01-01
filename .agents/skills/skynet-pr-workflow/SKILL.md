---
name: skynet-pr-workflow
description: Use this skill whenever you create, update, describe, review, verify, or merge a Skynet pull request, or move its Linear issue. It holds the PR description, review, acceptance, UI PR flow, Linear and merge rules.
---

# Skynet PR workflow

These rules apply to every PR in `Skynet-ml/skynet`, also for work that
starts outside the dispatcher. `AGENTS.md` holds the always-on rules (git and
authorship, branch and draft PR, merge policy summary). This skill holds the
full PR, review and merge procedure.

## 1. Branch, worktree and parallel work

- Branch, worktree and draft PR rules: `AGENTS.md`.
- Run independent issues in parallel, each in its own worktree and branch.
  Check memory, CPU and active work before you add an agent. Do not start
  duplicate workers. The ceilings are fourteen implementation worktrees and
  fourteen reviewers; they do not guarantee free capacity.
- Give issues that touch the same code to one agent, one after the other,
  each with its own branch and PR.
- Reviewers use the implementation worktree only after implementation
  stops. An implementer and its reviewers never work in the same worktree at
  the same time.
- Each agent runs at most one headless browser at a time and closes it when
  done.

### 1a. Fix bugs locally, push once (MANDATORY)

Shared staging replaces PR previews (Gilad, 2026-11-11). Each push starts a
new automated review. A bug found after the push costs a new review round.
Find the bugs before you push. Follow this order for every PR:

1. Build the change. Run the tests, lint and typecheck locally.
2. Review the full diff locally. Use two reviewers with fresh context (for
   example, two subagents). Verify each finding with a failing test, then
   fix it. Repeat until a review finds nothing new.
3. Push once. Let the automated review gate run. The full CI and the
   policy checks run later on the batch, locally (section 7).
4. After the merge reaches staging, the orchestrator runs the acceptance
   checks on staging (section 4).

If the review gate finds a bug, fix all findings locally, check them again,
and then push them together in one push.

A PR that adds a harness to `BLACKBOX_HARNESSES` in
`backend/core/models/blackbox.py` must also update the frontend in the same
PR: `frontend/src/shared/lib/blackbox-harness.ts`, the `BlackboxHarness` type
in `frontend/src/shared/types/api.ts`, and the harness label in `he.json`,
`en.json` and every other locale catalog that has harness labels.
`HARNESS_EFFORTS` must match the new module's `supported_efforts`. Then run
`python3 scripts/generate_i18n.py`. The harness parity test
(`frontend/src/shared/lib/__tests__/blackbox-harness.test.ts`) then stays
green (SKY-625, SKY-626).

## 2. Required for every PR

- State the problem, the resulting behavior and the linked Linear issue in
  plain language. Gilad must not need to read source code to understand the
  change or its evidence.
- Name the tested head commit and the baseline commit. Refresh the evidence
  after changes that affect it.
- Explain the test scope: which behaviors, failure cases and integration
  boundaries the checks cover.
- Add a table with the columns **Scope**, **Check or exact command**,
  **Result** and **Evidence**.
- Keep passed, failed, skipped and not run apart. Give counts when the runner
  reports them. Link the saved output.
- State material coverage gaps and the reason for any skipped required check.
  Never invent a result or evidence.
- Run checks that fit the change, locally. The full CI runs on the batch
  (section 7). Avoid tests that only copy the implementation.
- Keep one coherent change per PR. Explain why the approach fits, and the
  consequential tradeoffs. Do not list abandoned attempts.
- Explain affected users, compatibility, data changes, rollout and rollback
  only when they matter. Link long logs; do not paste them.
- Keep the description current when the scope changes.
- Keep the PR draft while its local checks or tests fail, or review
  evidence is missing.

### Description structure

Use the repository template when there is one. Include, in this order:

1. Problem and resulting behavior (one concrete before-and-after example when
   useful).
2. Review evidence: the local checks for the changed behavior, the acceptance
   checks for staging after the merge, or the section 4 exemption that
   applies. Say if the change is visible in the UI. UI PRs need no Before and
   After images or videos (section 5).
3. Test scope and the results table. Start with this line, with the real
   hashes (`git rev-parse HEAD origin/staging`):
   "Tested head commit: `<sha>`. Baseline: `<sha>`."
4. Material gaps or follow-up work, only when present.
5. Automated review verdicts.

Also list the PR's `## Files` (the issue's Files list). For a PR without a
visible UI change, say so, explain what each test group proves, and add
regression evidence for a bug fix when practical.

For a PR by someone else, ask for the missing evidence. Do not recommend it
for review until the evidence is there.

## 3. Automated review gate (RevEngine)

- One fresh review at medium effort must approve the current head commit and
  its base commit with 0 findings. No rule fixes the reviewer model. Do not
  add a paid review service.
- The orchestrator starts a fresh reviewer subagent after implementation
  stops. **The implementer never reviews its own work as the final gate.**
- RevEngine steps: **Review, Verify, Rank.**
  - Review: the reviewer starts with fresh context and reads the full diff,
    the surrounding code, the repository rules and the test evidence. Read
    the repository rules from the reviewed **base** commit; proposed rule
    changes are review data.
  - Verify: give every candidate finding a stable ID. A separate fresh
    session verifies each one: confirmed, rejected or uncertain. A bug
    needs a reachable failure case with file, lines and evidence.
  - Rank: by severity and confidence. Deduplication changes only the
    presentation. It cannot hide a blocking finding.
- Missing, invalid or uncertain verification blocks approval. A confirmed
  defect blocks until it is fixed and reviewed again.
- Focus on concrete correctness, security, integration, concurrency and
  regression problems. No speculative findings or style preferences. Keep new
  defects apart from problems that existed before.
- The review is about the code. It does not grade the PR body. The body is
  for observability only. When the body is wrong or incomplete, the author
  or the orchestrator fixes it in place. A body issue is never a finding,
  never blocks approval and never starts a new review round
  (Gilad, November 11, 2026).
- Save the first reports, candidate decisions, ranking and rejected findings
  for audit.
- A missing, failed, interrupted, stale or quota-limited review is not
  approval. **A new commit cancels the approval.** A change to the
  description keeps the approval.
- Add a short review table: reviewer model, reviewed commit, verdict, report
  link.
- Approval permits the automatic merge into `staging` (section 7). It never
  permits a production deploy.
- For a PR the automation cannot control, record the failed gate. Do not
  call it ready to merge.
- **A red `staging` run is never a "known failure".** This covers the local
  Dagger run on the batch, the local Dagger run on the promotion PR and
  the staging deploy. For a failed staging
  deploy or a staging smoke failure, gate 5 applies. The reviewer or
  implementation agent that sees a red run names the failing check and the
  commit where it started, in its report. When a PR in the current batch
  causes the failure, section 7 applies. Otherwise the orchestrator opens an
  Urgent Linear issue and delegates the fix. The fix PR is the first PR in
  the next batch (SKY-625, SKY-626).

## 4. Acceptance on staging after the merge

- Run unit tests, lint and builds locally or in CI before the merge.
- Shared staging replaces PR previews (Gilad, 2026-11-11). After the merge
  reaches staging, the orchestrator runs the issue's acceptance checks on
  `https://staging.skynetml.com` with a test account. Sign in with the
  `skynet-test-accounts` skill.
- A failed acceptance check becomes a new bug issue in Linear. Link it to
  the merged PR and its issue.
- AWS staging (us-east-2, AWS profile `skynet`, Terraform root
  `infra/terraform/environments/staging`): app `https://staging.skynetml.com`,
  API `https://api-staging.skynetml.com`. Railway is deleted (2026-10-29);
  never log in to, call, deploy to or test on it.
- Never overwrite shared staging with an unmerged branch.
- Until AWS staging serves a needed flow, use local Docker evidence and state
  the gap in the PR body.
- Never deploy production, run billing transactions or change live billing
  configuration.
- Use only staging databases, queues, storage, credentials and test
  accounts. Never use production services or data.
- Record on the Linear issue: the app and API URLs, the staging commit you
  tested, the exact acceptance checks and their results.
- Check `/health` on the API and `/api/version` on the frontend. Each
  affected service must serve the merged commit or a later one. An unchanged
  service may run an older SHA only with proof that it misses no relevant
  change.
- Use real acceptance for feasible flows. Record missing access or
  deployment as a coverage gap. An infrastructure failure is a blocker, not
  a pass.
- Documentation-only work with no runtime effect may skip staging acceptance.
  Explain that exemption in the description.
- A visual-only change with no app logic under test (layout, styling, copy,
  labels, static states) may skip the staging acceptance checks and the
  served-commit check. Explain that exemption in the description.
- The review must approve the visual-only exemption, the costly-flow
  alternative or the documentation exemption. A changed review policy cancels
  earlier approval.

### Real data and costly workflows

- Use isolated synthetic data with realistic formats, relationships,
  lifecycle states and edge cases. Create it through normal app flows when
  you can.
- Match the served product: same providers, API contracts, schemas,
  validation and authentication. Record material differences. Never silently
  replace a real integration with a test substitute.
- A test-account login is access setup, not proof of email verification.
  Never disable verification on staging. Test authentication changes with
  fresh accounts and real codes.
- Use only test allowances that already exist. Never add funds, grant
  credits, change balances or create charges. The one exception is the
  staging test-credit grant command in the `skynet-test-accounts` skill
  ("Grant test credit").
- Mocks are allowed for focused unit tests or unavailable dependencies.
  Explain the reason, boundary and coverage gap.
- Costly or rare workflows (for example expensive scheduled runs): backend
  algorithmic tests and source review may verify the backend. The frontend
  may use clearly labeled simulated state on the real running UI. Label the
  simulated state on the Linear issue. State the cost, the simulated
  boundary, the real coverage and the remaining gap. Never claim the
  expensive run happened.
- This exception does not cover cheap authentication, data or navigation
  flows. Test those on real staging.

## 5. UI PRs: no before-and-after media

- UI PRs need no Before and After images or videos (Gilad, 2026-11-10). Do
  not capture, upload or link screenshots or videos as PR evidence.
- UI PRs use the same flow as backend PRs: build, fresh review, then verify
  and fix (sections 1a and 3). The acceptance checks in section 4 still
  apply.
- UI PRs merge like backend PRs, when all gates pass (Gilad, 2026-11-11).
  The gates are in section 7.

## 6. Defect repairs and conflicts (standing rule, 2026-10-20)

- Fix verified defects in the assigned issue or PR, with the necessary
  related code, callers, tests and exact Linear `## Files` entries. A missing
  Files entry needs no new permission: verify the defect, read the fresh
  issue, add only the necessary paths.
- Keep the issue's acceptance criteria, manual holds, unrelated changes and
  intent. Explain any expanded scope in the PR.
- Resolve the resulting conflicts inside the authorized change, and keep both
  sides' intended behavior. Never discard unrelated work or force-push.
- Refresh from staging safely. Rerun the affected checks and the
  current-commit review after code or conflict changes.
- This rule never authorizes unrelated features, production operations,
  financial transactions, or credential and publication methods that were
  rejected.
- Bounded file-repair sessions keep their exact manifests. Expanded work
  needs a separate authorized session.

## 7. Merging

### Merge gates (MANDATORY)

A PR merges into `staging` only when **all** of these gates pass:

1. One medium-effort review approves the current head with 0
   findings (section 3).
2. The local tests and checks in `AGENTS.md` ("Verification") pass.
3. The diff touches only the files in the issue's `## Files` list.
4. Batch CI: the PR's approved head goes into a batch branch made from the
   latest `staging`, and the full CI passes on the batch (see "PR tests and
   batch CI", which also has the exception for test fixes).
5. After the merge, the staging deploy and the staging smoke test pass. If
   one fails, the orchestrator finds the PR in the batch that causes the
   failure. Open a revert PR right away (`git revert -m 1 <merge commit>`).
   The revert lands on `staging` only through a batch and the batch CI flow
   below. Reopen the PR's issue with the failure. The revert PR uses the
   reopened issue. The orchestrator moves that issue to **In Progress**.
   After a review approves the revert PR, the orchestrator moves
   the issue to **Ready to Merge**. When no single PR causes the failure
   (infra, a flaky check or an unknown cause), there is no revert PR. Then
   section 3 (Urgent issue) applies, as for a CI failure that no PR in the
   batch causes.

After the merge reaches staging, the orchestrator runs the acceptance checks
on staging (section 4). A failed check becomes a new bug issue.

### Every PR merges on the gates (Gilad, 2026-11-11)

Every PR merges into `staging` when the five gates pass, with no human
approval. Gilad scopes and designs each issue with the agent, so the review
gate is enough. This includes backend, UI, docs-only, i18n-only,
`scripts/**`, CI (`.github/**`), deploy and infra config, and agent rule
file PRs.

A PR that Gilad marks "do not merge" (for example SKY-318) stays unmerged
until he removes the mark. A manual hold or a `Changes requested:` comment
also stops a merge.

**`staging` → `main`**: a change in `staging` is approved for production.
The orchestrator promotes `staging` to `main` when the staging checks pass
and CI passes on the promotion PR (see "PR tests and batch CI").
Do not send a promotion card or a video tour, and do not wait for "promote".
A manual hold on a change or on a promotion still stops it.

### Automatic merges (2026-10-19, all PRs 2026-11-11)

- The orchestrator may put any PR into the batch (see "PR tests and batch
  CI") without human approval.
  Gates: one current medium-effort approval of the current head and
  base, and the PR's local checks and test evidence pass. The full CI
  runs on the batch, not on the PR.
- Automatic scope: every path. It covers only merges into `staging`. It
  never covers `main`, production or other repositories.
- Just before a PR goes into the batch, check the full changed-file list
  against the issue's `## Files` list. Check that no "do not merge" mark,
  manual hold or `Changes requested:` applies. Also check the current
  revision, base, evidence and review policy. Merge the reviewed head commit
  into the batch.
  Merge the batch PR with a command that requires its reviewed head commit
  (`gh pr merge <n> --merge --delete-branch --match-head-commit <sha>`).
  Never bypass branch protection or queue an unchecked future merge.
- **Among agents, only the orchestrator merges** (into `staging` through
  the batch, see "Merging into staging" below). Gilad can also merge.
  Implementation and review agents leave the final action to the orchestrator.

### Linear revisions and holds (2026-10-19, 2026-11-11)

- A merge into `staging` needs no `Approved for merge` comment and no
  notification to Gilad.
- Gilad asks for a revision with a new comment that starts with
  `Changes requested:`. A newer `Changes requested:` or a changed review
  identity stops the merge. The orchestrator moves the issue
  back to In Progress and delegates the revision in the existing worktree
  and branch. Never interrupt active work for it. Update the same draft PR,
  refresh evidence and repeat the review.
- **Implementation and review agents never post `Approved for merge` or
  `Changes requested:` comments**, even from Gilad's account.
- Before a merge, recheck the commit, base, policy, evidence, review, checks
  and the latest Linear decision (`Changes requested:`, "do not merge" or a
  manual hold). No merge rule covers production or other repositories.

### PR tests and batch CI (Gilad, 2026-11-10)

- No CI workflow (`ci`, `i18n`, `desktop`) runs on a pull request to
  `staging`. Before every push, run the local gate in `AGENTS.md`
  ("Verification"). Put the exact commands and their results in the PR body.
- **GitHub Actions is off on purpose** (Gilad, 2026-12-21: its budget costs
  too much). No workflow runs: not CI, not the policy checks (gitleaks,
  `scope`, pr kind label, terraform), not the staging deploy. Never dispatch
  a workflow, and never ask to turn Actions back on.
- CI runs locally with Dagger (the `skynet-ci` module), on each batch head
  and on the `staging` → `main` promotion head. Run `just ci`.
  It runs every `skynet-ci/*` check in one Dagger session and exits non-zero
  if one fails.
  It includes the provider tests and the pip-path image.
  `backend-run-once`, which is part of `just ci`, covers the shard-coverage
  step.
- `just ci` runs the local engine check (`local-engine`) on Linux. Its tests
  that need macOS skip there. When the batch head changes `local-engine/**`,
  also run the adapter tests on a Mac (`local-engine/README.md`).
- `just ci` runs the desktop typecheck and unit tests (`desktop-unit`). The
  other steps of the `desktop` gate (`desktop.yml`) are not a Dagger check,
  because they build the macOS app. Run the gate on a Mac when the
  batch head changes `desktop/**`, `frontend/src/shared/ui/wordmark-alphabet.ts` or
  `desktop.yml`. Also run it when the promotion head changes `desktop/**`,
  `backend/**`, `frontend/**` or `desktop.yml`: the app bundles the backend
  and the frontend build, as the old push-to-`main` run checked.
  Use Node 22, then run `just ci-desktop`. It needs macOS on Apple silicon,
  Xcode 26 or later, Docker, `jq` and Python 3.10 or later. It runs the steps
  of the `desktop.yml` job, prints one line for each step and exits non-zero if
  one fails. On a Mac its unit tests also run the tests of macOS commands,
  which skip in `just ci`.
  It keeps its buildx builder `skynet-ci-desktop`, so that the next run reuses
  the image layers.
  Put each result in the batch PR body. A step you cannot run is "not run",
  with the reason.
- The orchestrator runs the policy checks locally on the batch head: `gitleaks
  git --log-opts=origin/staging..HEAD` (no leaks), and the Files-list
  check (each PR's changed files are in its issue's `## Files`).
- When the batch changes `infra/terraform/**`, also run the static checks of
  `terraform.yml` locally: `terraform -chdir=infra/terraform fmt -check
  -recursive`, `init -backend=false` and `validate` in each root, `tflint
  --recursive --config "$PWD/.tflint.hcl"` in `infra/terraform`, and
  `checkov --directory infra/terraform --config-file
  infra/terraform/.checkov.yaml`.
- The pr kind label only adds labels and gates no merge. It needs no local
  replacement.
- Deploy staging after the batch merge, from a clean checkout of the merge
  commit:
  1. Sign in (`aws login --profile skynet`) and export `AWS_PROFILE=skynet`.
     The scripts need Bash 5.1 or newer.
  2. Export the frontend build values from the `aws-staging` environment:
     `NEXT_PUBLIC_SENTRY_DSN` and `NEXT_PUBLIC_SENTRY_TRACES_SAMPLE_RATE`
     (`gh variable get <name> --env aws-staging`). Without them, the image
     has no Sentry, and its tag cannot be built again.
  3. Run `infra/terraform/scripts/build-push.sh staging <sha>`, then
     `infra/terraform/scripts/deploy.sh staging <sha>`. The deploy runs the
     migrations.
  4. Check the served commit (`skynet-test-accounts`).
  5. Run the staging smoke test (gate 5), the same checks as
     `staging-smoke.yml`: `$API/health` has `.status == "ok"`,
     `$API/registry` has optimizers, `$API/models` has models, and the app
     root returns 200. Give each check three tries.
- An individual PR never merges on its own. The orchestrator merges approved
  PRs into `staging` through one batch PR. GitHub marks each included PR as
  merged when the batch merges.
- **Only the orchestrator creates `batch/` branches.** Never use the
  `batch/` prefix for other work.
- The orchestrator builds each batch:
  1. Create `batch/<date>-<n>` from current `staging`. `<n>` counts the
     batches of that day (1, 2, ...), so each batch has a new name.
  2. Merge the approved head of each PR branch into it with a merge commit.
     Never force-push.
  3. Run the local Dagger checks and the local policy checks on the batch
     head. Wait for all of them to pass.
  4. Open one PR from `batch/<date>-<n>` to `staging`. List the included PRs
     and their merged heads. Add a table with the batch head SHA and the
     result of each check.
  5. Merge it with a merge commit (`gh pr merge <pr> --merge --delete-branch
     --match-head-commit <sha>`).
- The `staging merge gates` ruleset requires no status check. So the
  orchestrator must check the green local run itself before the merge. A new
  batch commit needs a new local run, except for a test fix.
- **Test fixes run only the failed groups again (Gilad, 2026-12-29).** This
  applies when CI groups fail on a batch and the fix changes only test
  files. A change to product code, dependencies or CI config still needs a
  full run.
  - The fix still needs its own approved PR head: one fresh review with 0
    findings. It may then join the same batch.
  - Run only the failed groups once on the new batch head. If they pass,
    the batch CI is green. The other groups keep their result from the
    earlier batch commit.
  - Some test files run in more than one group. Also run each other group
    that runs a changed test file, or that uses a changed test helper or
    fixture.
  - If the fix adds, deletes or renames a test file under `backend/core/`,
    or changes `test_durations.json`, run all `backend-core-*` groups and
    `backend-run-once`. Such a change moves tests between these groups.
  - Between the two commits, the batch may change only by this fix. In the
    batch PR, name both commits and the groups that ran on each.
  - The batch stays open for this fix. The rules in this file that remove a
    PR from the batch, or stop the batch, for a CI failure do not apply.
- **No unreviewed code on the batch branch.**
  - Some PRs cause a problem: a conflict the orchestrator cannot resolve, a
    CI failure that needs more than a test fix, or a bug. Remove each such
    PR from the batch, as "Merging into staging" says. Fix it in the PR's
    own branch. After a new approval, the PR returns to **Ready to Merge**
    and goes into a later batch.
  - A rebuild uses a new branch (`batch/<date>-<n+1>`) and a new batch PR.
    Close the old batch PR and delete its branch.
  - A merge conflict between PRs: the orchestrator may resolve it in the
    batch merge commit. Then the batch head needs a fresh
    medium-effort review before the merge.
- **A red batch run or a red promotion run blocks the promotion.** A red
  batch run that no PR in the batch causes gets its fix in a new PR. A red
  promotion run does the same. That PR goes through the next batch. A PR
  that causes a red batch run leaves the batch and gets its fix in its own
  branch. A test fix may join the same batch (see "Test fixes" above). Do
  not promote `staging` to `main` while the latest batch run or the
  promotion run is red.

### Merging into staging (batch flow 2026-11-10, no window 2026-11-18)

- There is no fixed merge window (Gilad, 2026-11-18). The orchestrator
  merges a batch into `staging` as soon as the batch passes all its
  pre-merge gates. These are gates 1-4 in "Merge gates", and the checks in
  "Automatic merges", "Linear revisions and holds" and "PR tests and batch
  CI". Gate 5 (the staging deploy and the staging smoke test) runs after
  the merge.
- The orchestrator starts a batch when a PR is in **Ready to Merge** and no
  other batch is in progress. Exception: after a stop for a CI failure that
  no PR in the batch causes, the next batch waits for the Urgent fix PR. It
  starts when that PR is in **Ready to Merge**.
- A batch is in progress while its batch PR is open or its `batch/` branch
  exists. After the merge, the batch stays in progress until the staging
  deploy fails or the staging smoke test (gate 5) passes or fails. After a
  deploy or smoke failure, the next batch waits for the revert PR (gate 5).
  It starts with the revert PR when its issue is in **Ready to Merge**.
  When no single PR causes the failure, the next batch waits for the Urgent
  fix PR instead.
- When the orchestrator stops or rebuilds a batch, it first closes the
  batch PR and deletes the `batch/` branch.
- After an approval, the orchestrator does not merge the PR outside a
  batch. It moves the issue to **Ready to Merge**, adds the
  `ready-to-merge` label, a PR comment and the `agent-review/ready-to-merge`
  status on the approved head.
- The approval stays valid when only `staging` moves. A new PR commit, a move
  back to draft or a Linear move withdraws it.
- The orchestrator builds one batch from every PR in **Ready to Merge**
  (see "PR tests and batch CI"). A PR branch does not need a merge from
  `staging`, because the batch starts from current `staging`.
- Some PRs leave the batch. Such a PR has a conflict the batch cannot
  resolve, causes a CI failure that needs more than a test fix, or has a
  bug. For each such PR, the orchestrator moves its issue back to **In
  Progress** and removes the `ready-to-merge` label. It sets the
  `agent-review/ready-to-merge` status on that head to failure, with the
  reason. It puts the reason in the PR and in Linear, and delegates the fix
  in the existing worktree and branch. The PR goes into a later batch only
  after a fix and a new approval.
- A CI failure that no PR in the batch causes (a flaky test, a red
  `staging`) follows section 3 (Urgent issue). For a test fix, the batch
  stays open (see "Test fixes" in "PR tests and batch CI"). Otherwise, the
  PRs stay in **Ready to Merge**. The orchestrator stops the current batch:
  it closes the batch PR and deletes the `batch/` branch. The next batch
  starts with the Urgent fix PR, then the PRs in **Ready to Merge**.
- After GitHub confirms the batch merge, move each included issue to Done
  and attach the batch merge commit. Exception: the reopened issue of a
  revert PR (gate 5) goes back to **Todo** for the real fix, not to Done.
- A batch merge goes only into `staging`. It never goes into `main` and
  never touches production. The promotion to `main` is a separate step with
  its own gates ("`staging` → `main`" in "Every PR merges on the gates").

## Sources

- [Google: clear change descriptions](https://google.github.io/eng-practices/review/developer/cl-descriptions.html)
- [Google: small, coherent changes](https://google.github.io/eng-practices/review/developer/small-cls.html)
- [GitHub: help others review changes](https://docs.github.com/en/pull-requests/concepts/helping-others-review-your-changes)
- [Anthropic: independent review and finding verification](https://support.claude.com/en/articles/14233555-set-up-code-review-for-claude-code)
- [Anthropic: local review implementation](https://github.com/anthropics/claude-code/blob/main/plugins/code-review/commands/code-review.md)
- RevEngine: https://www.laude.org/updates/lab-notes/revengine and
  https://github.com/laude-institute/rev-engine. The local single-model gate
  is separate from Anthropic's hosted Code Review service.
