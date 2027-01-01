# Install and maintain (agent-ready)

Reference for coding agents. The always-on rules are in `AGENTS.md`.

One command installs a fresh clone or worktree. A second command keeps the
codebase healthy. Each one is a script that writes a log, plus an agent
prompt that reads the log.

| Recipe | What it does |
| --- | --- |
| `just setup` | Deterministic install: `uv sync`, `npm ci`, env files (never overwritten), Postgres/LiteLLM checks, migrations, i18n check. Safe to run again. |
| `just install-agent` | Runs the Setup hook (`claude --init-only`), then `/install`: the agent checks the log, fixes known issues, runs tests and reports. |
| `just install-hil` | Same as `install-agent`, but the agent asks the human before each choice. |
| `just maintain` | Report only: npm audit, pip-audit, Dependabot alerts, outdated deps, Alembic heads, merged worktrees, Docker, untracked files. |
| `just maintain-agent` | Runs `just maintain`, then `/maintain`: the agent explains the findings and proposes fixes as a PR. |

- `just setup` copies `frontend/node_modules` from another worktree when that
  install matches this `package-lock.json`. If no worktree matches, it runs
  `npm ci`. It also copies the type check, lint and build caches, so the first
  run of each is fast. The build cache uses about 450 MB in each worktree. The copy is not a link: a later edit stays in one worktree. The
  check does not hash each file. If a package is damaged, run
  `cd frontend && npm ci`.
- Scripts: `scripts/agent/init.sh`, `scripts/agent/maintain.sh`.
- Logs: `.claude/logs/init-latest.log`, `.claude/logs/maintain-latest.log`
  (gitignored). Logs never hold secret values.
- Prompts: `.claude/commands/install.md`, `install-hil.md`, `maintain.md`.
  Each has a **Common issues** list. Add a Problem / Solution pair when you
  solve a new failure.
- Claude Code: `.claude/settings.json` wires the scripts to the `Setup` hook
  (`init` matcher: `claude --init-only` or `claude -p --init`;
  `maintenance` matcher: `claude -p --maintenance`).
- Codex, Factory, Pi and other harnesses: run `just setup` or
  `just maintain`, then follow the matching prompt file.
- If `backend/.venv` is a symlink to a shared env, never run `uv sync` there.
  Give `uv run` the `--no-sync` flag; the `just` recipes add it. If the branch
  changes backend dependencies, use a real env in that worktree.

## Agent harness binaries

The backend's agents run on the Pi harness. The setup agent's GitHub tools
come from the GitHub MCP server. The Docker image installs both. For local
backend work, install them yourself:

```bash
npm install -g @earendil-works/pi-coding-agent@1.10.0
pi --version                            # 1.10.0

# github-mcp-server 2.1.0 (macOS arm64; use Darwin_x86_64 on Intel).
curl -fsSLO https://github.com/github/github-mcp-server/releases/download/v2.1.0/github-mcp-server_Darwin_arm64.tar.gz
echo "3fb2936c33416693a8b268442ab9b1e838d4fbb8c2a6813d8a77f87c3009ced6  github-mcp-server_Darwin_arm64.tar.gz" | shasum -a 256 -c -
tar -xzf github-mcp-server_Darwin_arm64.tar.gz github-mcp-server
mv github-mcp-server ~/.local/bin/      # any folder on PATH
```

- The Intel macOS checksum is
  `3c4b023b0d90bdc8f3a2ab63307ff55d293e98c27e733008eed0fa35aca55499`.
- If the binaries are not on `PATH`, set `PI_BINARY` and `GITHUB_MCP_BINARY`
  in `backend/.env` to their full paths. The tests that run the real Pi
  against a local fake model read the same `PI_BINARY`. Without Pi they skip.
- Without `pi`, agent turns fail with a clear error. Without
  `github-mcp-server`, a setup turn with GitHub linked fails with a clear error.
- The backend gives the server the user's GitHub token only in its
  environment. Never put a token on its command line.
- When you change a version, change the pins here, in `backend/Dockerfile`,
  in the `skynet-ci` module (GitHub MCP server) or `desktop/pi` (Pi), and in
  `backend/core/service_gateway/agents/github_mcp.py` or
  `backend/core/service_gateway/optimization/blackbox/harnesses/pi.py`.

## CI checks with Dagger

GitHub Actions runs the CI gates as Dagger checks. You can run the same
checks on your machine. You need Docker and the Dagger CLI v1.0.0-beta.25
(`curl -fsSL https://dl.dagger.io/dagger/install.sh | DAGGER_VERSION=v1.0.0-beta.25 sh`).

```bash
dagger generate -y                     # only after a module change
dagger check -l                        # list the checks
dagger check skynet-ci/frontend-lint   # run one check
just ci                                # run every check, one line per check
```

- The module is `.dagger/modules/skynet-ci/`. `dagger.toml` and `dagger.lock`
  are at the repo root. Commit `dagger.lock`.
- The generated `sdk/`, `clients/` and `uv.lock` in the module are committed.
  CI does not generate them. After a module change, run `dagger generate -y`
  and commit the result.
- `just ci` calls `dagger call skynet-ci run-all`. All checks share one session,
  so each dependency download runs once. The core shards, the PostgreSQL tests
  and one more check run at the same time. The frontend lint, the frontend
  unit tests and the local engine check run last, one after the other.
- A test must not skip in a check because a tool or a database is missing. The
  backend checks set `APP_TEST_STRICT_SKIPS`, so such a skip fails.
  `backend/required_tests.py` lists the allowed skip reasons. Local runs without
  the tool still skip.
- `backend-postgres` runs each `core/` test file that names a `*TEST_DB_URL`
  variable. A new variable needs a database in `POSTGRES_DATABASES` of the module
  and a place in `DATABASE_VARIABLES` of `backend/required_tests.py`.
- The checks use cache volumes for uv, npm and pip. The engine deletes them
  after each session when the Docker disk has less than 20% free space. Then
  the next session downloads all dependencies again.
  A `just ci` run that downloads the packages again adds about 9 GB to that disk.
  To check the free space:
  `docker exec dagger-engine-v1.0.0-beta.25 df -h /var/lib/dagger`.
- `backend-run-once` proves that each collected core test ran in exactly one
  shard. Alone, it runs all six shards.
- `local-engine` checks the adapter in `local-engine/`: the typecheck, the T3
  feature list, the adapter tests and the Python client test. It reads the T3
  commit and the Node version from `desktop/engine/pin.json`, and builds T3 in
  its own layer. Only a new pin builds it again. The container is Linux, so a
  test that needs macOS skips with a reason that starts with `needs macOS`. One
  test needs an older T3 and skips with `needs an older T3`. Any other skip
  fails. Run `npm test` in `local-engine/` on a Mac for the macOS tests.
- The checks load the whole repository, not a part of it. Backend tests read
  frontend and desktop files, and frontend tests read backend files.
- A check fails with exit code 1 and prints the failed command's output.
- Do not log in to Dagger Cloud. The checks need no secrets.
