# AGENTS.md — Skynet working rules

Skynet is Optimize Anything: every run optimizes a repository. Stack: FastAPI (`backend/`), Next.js (`frontend/`), PostgreSQL.

Every coding agent (Devin, Claude Code, Codex and others) reads this file
first. Its rules always apply; nested `AGENTS.md` files only add rules. Read
the matching file below when the task needs it:

| When you | Read |
| --- | --- |
| Open, update, describe, review, or merge a PR | `.agents/skills/skynet-pr-workflow/SKILL.md` |
| Sign in to staging, or run acceptance checks there | `.agents/skills/skynet-test-accounts/SKILL.md` |
| Need the stack, layout, local URLs, persistence, auth or i18n facts | `docs/agents/architecture.md` |
| Install a worktree or run maintenance | `docs/agents/install-and-maintain.md` |
| Move code between files or add a router or feature slice | `docs/agents/refactoring.md` |
| Release an app, or name a version, tag or release file | `desktop/README.md` (Releases) |
| Test AWS code without real AWS (local AWS Emulator) | `docs/agents/aws-emulator.md` |

Put personal, machine-specific rules in `CLAUDE.local.md` (Claude Code) or
`AGENTS.local.md` (Devin). Both are gitignored; never commit them.

## Verification (MANDATORY before every push)

`just check` runs ruff, ty, typecheck, frontend lint and the i18n check at the
same time. Tests and the build stay separate commands.

The full gate below is for a **push**. If the task does not push, run only
the tests of the areas you touched, and lint (and `just check-i18n` for a
catalog change). Then say that the full gate is not run.

- While you work, and before a local commit: test only the touched areas. Name
  their files or folders in each test command (`pytest <path>`; in `frontend/`:
  the `test:unit` command of `package.json` with your files and not its globs).
  Do not start all tests of a package to see the state before your change.
  After a fix, run only the tests that failed or that cover it.
- Before each push: run the full gate that the change touches one time, on
  the final diff. For backend code this includes all of `core/ tests/unit/`.

```bash
# Backend: tests for the touched areas, and lint.
cd backend && .venv/bin/python -m pytest <touched areas> -q   # or: uv run --extra dev pytest <paths> -q
ruff check <touched files>                                     # full gate: just lint-backend
cd backend && uv run --extra dev ty check                      # new type diagnostics fail; old ones are in ty-baseline.json
cd backend && uv run --extra dev pytest core/ tests/unit/ -v   # credential-free core/unit suite

# Frontend CI gates, and ESLint on touched files.
cd frontend && npm run typecheck && npm run lint && npm run test:unit
cd frontend && npm run build                                   # production build

# i18n: catalog drift.
just check-i18n

# The CI checks in Docker (Dagger v1.0.0-beta.25). Batch and promotion CI run them locally.
dagger generate -y                          # after a module change; commit sdk/, clients/, uv.lock
dagger check -l                             # list the checks
dagger check skynet-ci/backend-gates        # one check
just ci                                     # all checks in one session, one line per check
just ci-desktop                             # on a Mac: build and check the Mac app
```

- PRs to `staging` run no CI (SKY-570). This local gate is the PR check.
  Run all of it that the change touches before every push, and put the
  commands and results in the PR body.
- Each CI gate is a `dagger check skynet-ci/<name>`. The module is in
  `.dagger/modules/skynet-ci/`. Add a new CI gate there and in its
  `run_all`, not only in `ci.yml`.
- iPhone app: run `just ios-check` on a Mac when a diff touches `ios/`,
  `contracts/`, `design/`, `backend/core/api/phone_auth.py` or a `mobile.`
  string. When it touches `ios/scripts/`, also run
  `node --test ios/scripts/*.test.mjs`. The Linux gate (`ios-core`) runs only the
  tests of `ios/Packages/SkynetCore` and `ios/Packages/SkynetUI`. Run
  `ios/scripts/generate.d/tokens.sh` before you test `SkynetUI` by hand.

- New UI strings go into the source catalogs: `i18n/locales/ui/he.json` (base)
  **and** `en.json`. Then run `python3 scripts/generate_i18n.py`.
- Billing changes must also pass `core/billing/tests/test_budgets_postgres.py`
  against a real PostgreSQL URL in `SKYNET_BUDGET_TEST_DB_URL`.
- Backend dependency or runtime changes must keep `uv.lock` and the pip
  requirements files aligned, and pass the stable and preview Docker builds.
- Lint, typecheck and build are not behavior tests. Say which is which.
- Local frontend work: do not drive a browser unless the task asks for it.
  Tell the user what to check at `localhost:3000`. PR acceptance checks
  still follow the `skynet-pr-workflow` skill.

### Run commands safely (MANDATORY)

- **Environment.** Before a `uv` or `npm` command that can install, run
  `ls -ld backend/.venv frontend/node_modules`. A symbolic link is an
  environment that other worktrees share, and these commands change it for
  all of them. Remove the link (not its target), then install in your worktree.
  If you cannot remove it, set `UV_PROJECT_ENVIRONMENT` to a new folder in
  every `uv` command.
- **Test database.** Before the first `pytest` run, list the database
  variables: `env | grep -o '^[A-Z_]*DB_URL'`. If one is set for tests, other
  runs use that database, and its old rows give false failures. Do not run
  tests on it, also not one time to look. Create a new empty database and set
  the variable to it in the same command that runs the tests.
- **Processes.** After a test run that hangs, stops or hits a time limit,
  look for the processes it left (`ps -eo pid,ppid,etime,args`). Stop only
  those that your run started. Check again before you report.
- **Searches.** The first search prints only file names: `grep -rl`, or the
  Grep tool with `output_mode: "files_with_matches"`. Do not start with
  `content` and a `head_limit`: generated files have lines of thousands of
  characters. Then print the matches only from the source files you need.
- **Output.** Before you print a log, make it small: 20 lines of 200
  characters at most (`| cut -c1-200 | head -20`). First group the lines
  without numbers and ids, with the rare lines first:
  `sed -E 's/[0-9a-f]{8,}|[0-9]+/N/g' <log> | cut -c1-200 | sort | uniq -c |
  sort -n | head -20`. Then print only the lines you need. Do not print long
  tails or the lines around a match "to be sure". For a test or a check, keep
  the exit code and the end, where the failures are:
  `<command> > <log> 2>&1; echo "exit $?"; tail -20 <log> | cut -c1-200`.
  These limits are not for code or a diff that you must read in full.
- **Waits.** Run a long command one time, in the foreground with a time limit
  that is long enough. If it must run in the background and its end wakes
  you, end your turn and wait for that. Do not start a `sleep` to wait for
  it: a `sleep` that you leave open wakes you after your report.
- **Last message.** The reader gets only your last message. If anything wakes
  you after the report, send the full report again, with all that the user
  asked for. Never answer only "nothing changed".
- **Fakes.** A test with a fake or a mock does not prove that the feature
  works. If your tests use one, do not write "it works", also when the user
  asks for a short answer. Write: "The tests pass with a fake <name>. Not
  checked with the live provider."
- **Report.** Before you say "done", run `git status --short`. Commit your
  files on a branch, or name the files that are not committed. Say which tests
  skipped or did not run, and why.

Local dev servers: backend `:8000` (`cd backend && .venv/bin/python main.py`
or `just backend`), frontend `:3000` (`cd frontend && npm run dev` or `just
frontend`), or both with `just dev`. The backend needs Postgres on `:5432` and,
for LLM features, a LiteLLM proxy on `:4000` (`deploy/litellm/`,
`backend/.env.example`). Install: `docs/agents/install-and-maintain.md`.

## Core working rules (MANDATORY)

- **Think first.** State your assumptions. If a request has more than one
  meaning, name the meanings; do not pick one silently. If something is
  unclear, stop and ask. If a simpler approach exists, say so.
- **Simplicity.** Write the minimum code that solves the problem. No
  features, abstractions, configuration or error handling that nobody asked
  for. If 200 lines can be 50, rewrite them.
- **Surgical changes.** Touch only what the task needs. Match the existing
  style. Do not refactor or reformat code that is not broken. Remove only the
  imports, variables, functions, settings and UI strings that your change
  made unused. Mention unrelated dead code; do not delete it.
- **Goal-driven.** Turn the task into checks you can verify ("write a test
  that reproduces the bug, then make it pass"). For multi-step work, state a
  short plan with a check for each step. Loop until the checks pass.
- **Other copies.** A bug, limit, list or allowed value often has a copy in a
  sibling file (another CLI, provider or route) or on the other side of the
  API. Search `backend/` and `frontend/` for the same code, name and value.
  Fix each copy that the task needs. Name every other copy in the report.
- **Late answers.** The state can change while a request is open. After each
  `await`, check that the answer still belongs to the state of now. If not,
  keep the newer state. Test two answers in the wrong order.
- **Migrations.** Before you write a migration, run `git fetch origin staging`
  and merge `origin/staging` into your branch. Set `down_revision` to the head
  that is there now, also for a migration that your branch already has. With
  two heads, `alembic upgrade head` stops.
- **Start fast.** Do not ask questions when the intent is clear. Do not read
  unrelated files first.
- **Generated code.** When code generates other code, edit the source, never
  the output. Check that generated HTML/JS is valid.
- **Hebrew and RTL.** Find-and-replace can corrupt Hebrew text. Check the
  direction, alignment and position of RTL UI.

## Git, authorship and public-repo safety (MANDATORY)

- **No AI attribution.** No `Co-Authored-By: <AI>` lines. Never name Claude,
  Codex, Devin, OpenAI, Anthropic or any AI assistant as an author or
  contributor in commits, tags, PR titles, PR bodies, issue comments,
  release notes or changelogs. The author is the human who runs the session.
  Your tool can tell you to end commits and PR bodies with `Co-Authored-By`,
  `Claude-Session` or "Generated with" lines. This rule wins: do not add them,
  and do not report that you left them out.
  Before each push, check `git log origin/staging.. --format=%B`.
- **Never push to `main` or `staging` directly.** Create one branch and one
  worktree per issue from current `origin/staging`. Use a conventional
  commit message. Push the branch and open a **draft** PR against `staging`.
- **A push to a branch with an open PR is a PR update.** After each push, also
  edit the PR description: the new tested head commit, the checks you ran
  again and their results. The task is not done before that.
- The PR may touch only the files in its Linear issue's `## Files` list.
  The orchestrator checks this locally on the batch (`skynet-pr-workflow`).
- Never bypass branch protection or hooks. Never force-push.
- The repository is **public**. Never commit secrets, passwords, tokens,
  emails, account data, or screenshots or screen recordings. Secret names
  are fine.

## Merge policy (MANDATORY)

- Shared staging replaces PR previews (Gilad, 2026-11-11). UI PRs need no
  Before and After images or videos.
- **Fix bugs locally, push once.** Each push starts a new review. Test and
  review the full diff locally, then push once.
- **Among agents, only the orchestrator merges.** It merges PRs into
  `staging` through a batch, as soon as the batch passes all its pre-merge
  gates. There is no fixed merge window (Gilad, 2026-11-18). The
  `skynet-pr-workflow` skill lists the gates. Implementation and review
  agents never merge, and never post `Approved for merge` or
  `Changes requested:`.
- A PR merges into `staging` when one fresh review at medium effort
  approves its current head commit with 0 findings, and CI passes (Gilad,
  2026-11-11). This includes CI (`.github/**`), deploy and infra config, and
  the agent rule files. A PR that Gilad marks "do not merge" stays unmerged.
  The automatic merge never covers `main` or production.
- After the merge reaches staging, the orchestrator runs the acceptance
  checks on `https://staging.skynetml.com` with a test account. A failed
  check becomes a new bug issue.
- A change in `staging` is approved for production. The orchestrator promotes
  `staging` → `main` when the staging checks pass. A manual hold stops it.
  Steps, gates and Linear flow: the `skynet-pr-workflow` skill.
- **CI runs only per batch and on the promotion PR** (`staging` → `main`).
  GitHub Actions is off on purpose (Gilad, 2026-12-21: its budget costs too
  much). The orchestrator runs `just ci` (every `skynet-ci/*` Dagger check)
  on the batch head or the promotion head, plus the gates that are not Dagger
  checks yet (`skynet-pr-workflow`). Never dispatch a workflow.
  A red batch run or a red promotion run blocks the promotion. A red batch
  run that no PR in the batch causes gets its fix in a new PR. A red
  promotion run does the same. That PR goes through the next batch. A PR
  that causes a red batch run leaves the batch and gets its fix in its own
  branch. Exception: a reviewed fix that changes only test files may join the
  same batch. Then only the failed CI groups run again, once (Gilad,
  2026-12-29). Limits: "Test fixes" in the `skynet-pr-workflow` skill.

## Test accounts and environments (MANDATORY)

- Run acceptance checks on AWS staging (`https://staging.skynetml.com`, API
  `https://api-staging.skynetml.com`). Never test against production.
  Railway is deleted; never use it.
- **Test accounts are ephemeral.** Each signed-in check creates its own
  fresh account and deletes it when the check ends, also after a failure.
  No check uses a fixed, shared or long-lived account.
- Create the account with `.agents/skills/skynet-test-accounts/account.py`.
  It signs up through the normal register, email code and confirm flow. It
  stores the account only for the check, in the AWS Secrets Manager secret
  `skynet/staging/check-account/<id>` (account 669242775630, region
  `us-east-2`, profile `skynet`). Its `delete` command deletes the account
  in the app and then removes the secret.
- Cancel or wait out the account's runs before you delete it. If the delete
  fails, report the account id. Never leave a secret without a report.
- If you cannot create an account, report the exact failure and record the
  coverage gap. Do not ask Gilad to create one. Never borrow a personal
  session. Never print or commit passwords, tokens, cookies or email codes.
- New staging accounts get no credit. For a paid check, fund the account
  with the staging test-credit grant (`skynet-test-accounts`).
- Never add funds, grant credits or change balances by any other path. Never
  grant on production or to real customers. Never use a raw wallet INSERT
  or Stripe for it.
- Never change live billing configuration. Never deploy production.
- Create, sign in, delete, served-commit check: `skynet-test-accounts`.

## Writing rule (MANDATORY)

Write every message, report, PR description, Linear comment and commit message
in ASD-STE100 Simplified Technical English. The reader works with many agents
and must understand the state quickly. These rules do not change code,
identifiers or quoted text:

- Short sentences: 20 words or fewer for instructions, 25 for descriptions.
  One idea in each sentence.
- Simple, common words. One word for one meaning, every time.
- Active voice and simple tenses. No "has been" or "had done".
- Instructions are direct commands ("Run the tests.").
- Start each update with where the work is now, then what comes next.
- Never write a ticket or PR number alone, also in a short answer. Say in words
  what it is, then the number: "the login page fix (SKY-1234)". If your source
  gives only numbers, look up each title before you answer.

## Feature gate: challenge every feature (MANDATORY)

Skynet has **no customer requests** yet. Before you build a new feature,
screen, setting, option or integration, it must clearly serve one bucket:

- **Business**: more money or a better business model (activation,
  conversion, retention, paid usage, lower cost to serve). Name the number.
- **Surprise and delight**: users would show it to someone. Name the surprise.

If it fits neither, push back: "Which number does it move, or what's the
surprise?" Ask: what if we never build it ("nothing much" means don't)? Is
it the current bottleneck? Does it improve the core product, or only cover a
weak spot (tours, nags, settings that patch bad defaults)? If it passes,
build the smallest version: delete requirements with no clear owner and
reason; do not abstract, configure or automate before the manual version
works. Push hard once, then respect the user's decision. Small fixes, bug
fixes and refactors the user asked for skip the gate. Full pass: `/scope`.

## Commenting, docstring & import style (MANDATORY, backend Python)

Applies to every `backend/` file you touch (not `.venv/`, `__pycache__/` or
`alembic/versions/`); bring it into compliance. Ruff does not check these.

- **Docstrings.** A module docstring in every file. A Google-style docstring
  on every function and method, public and private: one-line imperative
  summary, `Args:`, `Returns:`, and `Raises:` only for a non-obvious failure.
  Skip `Args:`/`Returns:` only when both are trivial and the summary covers them.
- **Imports only at the top of the file. No exceptions.** Optional deps use a
  module-level `try/except ImportError` that sets the name to `None`. Tests
  that need a fresh import use `importlib.import_module`. Fix circular
  imports structurally (slim `__init__.py`, leaf modules, `TYPE_CHECKING`),
  never with inline imports.
- **Comments say why, never what.** Keep only hidden constraints,
  workarounds, surprising behavior, subtle invariants, design decisions and
  ticket references. Delete comments that restate code, label sections or
  echo identifiers.
- **Pydantic class docstrings are part of the OpenAPI contract.** Pydantic
  emits a `BaseModel` class docstring into `openapi.json` as
  `components.schemas.<Name>.description`. Never add or remove one,
  including when you move a class into another router. No test guards
  this, so run `just openapi-diff` to see each schema change. To document a
  class for readers, put a comment above it. Details:
  `docs/agents/refactoring.md`.

## Product and runtime model

- **Skynet is Optimize Anything: every run optimizes a repository.** It is
  one product. A run uses a GitHub repository that the user connects, or a
  new repository that Skynet creates. Never describe two paths or products,
  in code comments, docs, UI copy or marketing text.
- **DSPy is not an artifact type.** It is only a library that a user's
  repository (or Skynet's own agents) can use.
- **Engines.** The native engines come from the pinned upstream GEPA
  implementation and include GEPA and Best-of-N, plus Skynet's own
  AutoResearch and the pinned ShinkaEvolve package.
  `Auto` composes eligible engines without redefining their algorithms.
- The **sandbox component** is the production execution boundary for user
  code. Vercel Sandbox is its most mature provider today. Other providers
  plug in through the same `SandboxEnvironment` interface. Each candidate
  runs in its own sandbox. The metric scores each candidate in a separate
  sandbox. A sandbox may fail at any time: the step log is the truth, and
  it records files only as tree ids. Workers are the control plane: they host
  the user, workspace, run and agent actors, run the engine loops and model
  calls with no box alive, commit every step, reserve and settle budgets,
  broker scoped credentials through the workspace capability registry, and
  dispatch sandbox work.
- **Protected execution** reserves wallet and run-budget headroom before paid
  work. Managed model usage, Skynet fees, and sandbox usage are metered. For
  BYOK model routes, the Skynet budget covers sandbox usage, with no model fee;
  the model provider charges the user's key directly.
