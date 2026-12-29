# Skynet Justfile — task runner for dev, test, and agent workflows
# Usage: just <recipe> [args]
# Requires: https://github.com/casey/just

# Backend dependency manager: "uv" (default) or "pip". Toggle per-invocation
# with `just pkg=pip test`, or persist it with `export SKYNET_PKG=pip`.
pkg := env_var_or_default("SKYNET_PKG", "uv")
# Command prefix that runs inside the backend env. uv wraps with `uv run`
# (auto-syncing on demand); pip runs the tool directly, so `just install` the
# deps first. `_dev` additionally pulls the dev extra under uv.
# A symlinked backend/.venv is shared: a sync here would point the editable
# install of every worktree at this one, so uv then runs without a sync.
_shared := `[ -L backend/.venv ] && echo "--no-sync " || true`
_run := if pkg == "uv" { "uv run " + _shared } else { "" }
_dev := if pkg == "uv" { "uv run " + _shared + "--extra dev " } else { "" }

default:
    @just --list

# Install backend deps (with dev tools) for the selected manager. The pip path
# needs this once before backend/test/lint; the uv path resolves on demand.
install:
    @[ ! -L backend/.venv ] || { echo "backend/.venv is a symlink to a shared env; remove the link first" >&2; exit 1; }
    cd backend && {{ if pkg == "uv" { "uv sync --extra dev" } else { 'pip install -e ".[dev]"' } }}

# Steps: deps, env files, Postgres/LiteLLM checks, migrations, i18n check.
# Log: .claude/logs/init-latest.log
# Deterministic install for a fresh clone or worktree (safe to run again)
setup:
    bash scripts/agent/init.sh

# `claude --init-only` runs the Setup hook (init); /install does the rest.
# Other harnesses: run `just setup`, then follow .claude/commands/install.md.
# Install, then an agent checks the log, fixes known issues and reports
install-agent:
    claude --init-only
    claude "/install"

# Install with an agent that asks you before each choice
install-hil:
    claude --init-only
    claude "/install-hil"

# Covers advisories, Dependabot, outdated deps, Alembic heads, worktrees,
# Docker and leftover files. Log: .claude/logs/maintain-latest.log
# Health report for the codebase (report only)
maintain:
    bash scripts/agent/maintain.sh

# Other harnesses: run `just maintain`, then follow .claude/commands/maintain.md.
# Health report, then an agent explains it and proposes fixes as a PR
maintain-agent:
    -bash scripts/agent/maintain.sh
    claude "/maintain"

backend:
    cd backend && {{_run}}python main.py

frontend:
    cd frontend && npm run dev

# Motion Studio's companion server for `next dev` (https://motion.dev/docs/studio)
studio:
    cd frontend && npm run studio

# Start both (backend in background, frontend in foreground)
dev:
    cd backend && {{_run}}python main.py &
    cd frontend && npm run dev

test-unit:
    cd backend && {{_dev}}pytest core/ tests/unit/ -v

# Ship a Mac app update: build, sign, notarize, upload (desktop/README.md, "Shipping an update")
[positional-arguments]
desktop-release version *args:
    cd desktop && npm ci && node scripts/release-mac.mjs "$@"

# Build the Windows installer, on an x64 Windows computer (desktop/README.md, "Windows")
desktop-windows:
    cd desktop && npm ci && npm run build:win

# Run the scripts in ios/scripts/generate.d, then make the Xcode project
ios-generate:
    bash ios/scripts/generate.sh

# Needs a Mac with Xcode. A second start waits for the first.
# Build the iPhone app, then run its unit tests and the smoke test on a simulator
ios-check:
    node ios/scripts/check.mjs

# Send an iPhone build to TestFlight: archive, verify, upload (ios/scripts/release.mjs)
[positional-arguments]
ios-release version *args:
    node ios/scripts/release.mjs "$@"

# Start a local AWS Emulator in Docker (docs/agents/aws-emulator.md)
aws-emulator:
    bash scripts/aws-emulator.sh start

# Stop the local AWS Emulator
aws-emulator-stop:
    bash scripts/aws-emulator.sh stop

# Opt-in S3, EC2 and deploy-script tests on the emulator; a skip counts as a failure
test-aws-emulator: aws-emulator
    cd backend && AWS_EMULATOR_REQUIRED=1 {{_dev}}pytest tests/aws_emulator -v
    AWS_EMULATOR_REQUIRED=1 bash infra/terraform/scripts/tests/test-aws-emulator.sh

# Frontend type check via build
test-frontend:
    cd frontend && npm run test:unit && npm run build

test: test-unit test-frontend

lint-backend:
    cd backend && {{_run}}ruff check .
    cd backend && {{_dev}}ty check

# Needs no database. Exits 1 when the schema differs, 2 when it cannot compare.
# Print how this branch changes openapi.json compared to its merge base
openapi-diff base="origin/staging":
    cd backend && {{_dev}}python scripts/openapi_diff.py {{base}}

lint-frontend:
    cd frontend && npm run lint

lint: lint-backend lint-frontend

# The static part of the pre-push gate in AGENTS.md: no tests, no build. Exits non-zero if a check fails.
# Run ruff, ty, typecheck, ESLint and the i18n check at the same time
check:
    #!/usr/bin/env bash
    set -uo pipefail
    # Job control gives each check its own process group, so an interrupt also stops its child processes.
    set -m
    logs=$(mktemp -d "${TMPDIR:-/tmp}/skynet-check.XXXXXX") || exit 1
    echo "Full logs: $logs"
    names=() pids=()
    trap 'for pid in "${pids[@]}"; do kill -- "-$pid"; done 2>/dev/null; echo "FAIL interrupted"; exit 130' INT TERM HUP
    check() {
        names+=("$1")
        { bash -c "$2"; code=$?; echo "$SECONDS" >"$logs/$1.seconds"; exit "$code"; } >"$logs/$1.log" 2>&1 </dev/null &
        pids+=("$!")
    }
    check i18n 'python3 scripts/generate_i18n.py --check && python3 scripts/generate_design_tokens.py --check'
    check ruff 'cd backend && {{_dev}}ruff check .'
    check ty 'cd backend && {{_dev}}ty check'
    check typecheck 'cd frontend && npm run typecheck'
    check lint-frontend 'cd frontend && npm run lint'
    failed=0
    for i in "${!pids[@]}"; do
        name=${names[$i]}
        # A killed check also gives a non-zero code here, so only a finished, clean check passes.
        if wait "${pids[$i]}"; then result=PASS; else result=FAIL; fi
        echo "$result $name $(cat "$logs/$name.seconds" 2>/dev/null || echo '?')s"
        [ "$result" = PASS ] && continue
        failed=$((failed + 1))
        echo "--- last 80 lines of $logs/$name.log"
        tail -n 80 "$logs/$name.log"
        echo "---"
    done
    echo "${#pids[@]} checks, $failed failed, ${SECONDS}s"
    [ "$failed" -eq 0 ]

# Prints one line per check with its time and a few lines of causes for each failed command. Exits non-zero if a check fails.
# Run every CI check in Docker, in one Dagger session
ci:
    #!/usr/bin/env bash
    set -uo pipefail
    log=$(mktemp "${TMPDIR:-/tmp}/skynet-ci.XXXXXX")
    echo "Full log: $log"
    dagger call --progress=plain skynet-ci run-all 2>&1 | tee "$log" \
        | grep --line-buffered -aoE '(PASS|FAIL) [a-z0-9-]+ [0-9]+s$|CAUSE [a-z0-9-]+ [0-9]+: .*|[0-9]+ checks, [0-9]+ failed, [0-9]+s$' \
        | awk '!seen[$0]++ { print; fflush() }'
    # grep exits non-zero when no line matches, so report the exit code of dagger.
    code=${PIPESTATUS[0]}
    [ "$code" -eq 0 ] || echo "Failed. Full log: $log"
    exit "$code"

# The steps of desktop.yml that build and check the macOS app, so they cannot run in Docker. Needs Node 22, Python 3.10 or later, Xcode 26 or later, Docker and jq.
# Build and check the Mac app, one line per step
ci-desktop:
    bash desktop/scripts/mac-gate.sh

format:
    cd backend && {{_run}}ruff format .

fix:
    cd backend && {{_run}}ruff check --fix .

# Verify the generated i18n artefacts are in sync with i18n/locales/he.json.
# Delegates to the script's built-in --check mode (renders artefacts in
# memory and exits non-zero on drift, without touching the working tree).
# Also compares design/tokens.json with the web's globals.css.
check-i18n:
    python3 scripts/generate_i18n.py --check
    python3 scripts/generate_design_tokens.py --check

info:
    @echo "Project: Skynet"
    @echo "Branch: $(git rev-parse --abbrev-ref HEAD 2>/dev/null || echo 'not a git repo')"
    @echo "Python: $(python3 --version 2>/dev/null || echo 'not installed')"
    @echo "Node: $(node --version 2>/dev/null || echo 'not installed')"

cli:
    claude

plan task:
    claude -p "/scout-and-plan {{task}}"

implement task:
    claude -p "/implement {{task}}"

review:
    claude -p "/review"
