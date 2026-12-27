#!/usr/bin/env bash
# Deterministic install for a fresh clone or worktree. Safe to run again.
#
# Runs from `just setup` and from the Claude Code Setup hook (`init` matcher,
# fired by `claude --init-only` or `claude -p --init`). The /install prompt
# reads the log this script writes to .claude/logs/init-latest.log.
#
# Rules: never overwrite an existing .env file, never print a secret value.

# shellcheck source=scripts/agent/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
start_log init
cd "$ROOT" || exit 1

# --- Tools -------------------------------------------------------------------
missing=""
for tool in uv node npm python3; do
  have "$tool" || missing+=" $tool"
done
if [ -n "$missing" ]; then
  record FAIL tools "missing:$missing"
else
  record OK tools "uv $(uv --version | awk '{print $2}'), node $(node --version), python3 $(python3 -c 'import sys;print(sys.version.split()[0])')"
fi
for tool in just docker pg_isready gh; do
  have "$tool" || record WARN "tool:$tool" "not installed (optional)"
done

# --- Git hooks ---------------------------------------------------------------
# .githooks/pre-commit runs gitleaks on staged changes. Keep a hooks path that
# someone set on purpose.
hooks_path="$(git config --get core.hooksPath || true)"
if [ -z "$hooks_path" ]; then
  git config core.hooksPath .githooks
  record OK hooks "core.hooksPath set to .githooks"
elif [ "$hooks_path" = .githooks ]; then
  record OK hooks "core.hooksPath is .githooks"
else
  record WARN hooks "core.hooksPath is $hooks_path, not .githooks; the gitleaks hook is off"
fi
have gitleaks || record WARN "tool:gitleaks" "not installed; the pre-commit hook blocks commits (brew install gitleaks)"

# --- Env files ---------------------------------------------------------------
# A new copy gets random auth secrets, so the backend and frontend agree with
# no human step. An existing file is never changed.
replace_placeholder() {
  local file="$1" key="$2" value="$3"
  python3 - "$file" "$key" "$value" <<'PY'
import sys
path, key, value = sys.argv[1:4]
lines = open(path).read().splitlines(keepends=True)
out = [f"{key}={value}\n" if l.startswith(f"{key}=change-me") else l for l in lines]
open(path, "w").write("".join(out))
PY
}

shared_secret="$(python3 -c 'import secrets;print(secrets.token_urlsafe(32))')"
copy_env() {
  local example="$1" target="$2"
  if [ -f "$target" ]; then
    record OK "env:$target" "exists, not changed"
    return
  fi
  cp "$example" "$target"
  replace_placeholder "$target" BACKEND_AUTH_SECRET "$shared_secret"
  replace_placeholder "$target" AUTH_SECRET "$(python3 -c 'import secrets;print(secrets.token_urlsafe(32))')"
  record OK "env:$target" "created from $example with new auth secrets"
}
copy_env backend/.env.example backend/.env
copy_env frontend/.env.example frontend/.env.local

# Report only whether each key has a real value. Never print the value.
env_state() {
  local file="$1" key="$2" line
  line="$(grep -E "^$key=" "$file" 2>/dev/null | tail -1)"
  case "${line#*=}" in
    "") echo missing ;;
    *replace-me*|*change-me*|*your-company*) echo placeholder ;;
    *) echo set ;;
  esac
}
for key in REMOTE_DB_URL BACKEND_AUTH_SECRET; do
  state="$(env_state backend/.env "$key")"
  [ "$state" = set ] && record OK "backend:$key" set || record WARN "backend:$key" "$state — edit backend/.env"
done
for key in NEXT_PUBLIC_API_URL AUTH_SECRET BACKEND_AUTH_SECRET; do
  state="$(env_state frontend/.env.local "$key")"
  [ "$state" = set ] && record OK "frontend:$key" set || record WARN "frontend:$key" "$state — edit frontend/.env.local"
done

# --- Dependencies ------------------------------------------------------------
# A sync through a link changes the shared env of every other worktree.
if [ -L backend/.venv ]; then
  record FAIL "uv sync" "backend/.venv is a symlink; remove it and run again"
else
  timed "uv sync" bash -c "cd backend && uv sync --extra dev --frozen"
fi

# npm ci deletes node_modules first, so skip it when the install already
# matches the lockfile. Turbopack needs a real node_modules dir, not a symlink.
lock=frontend/package-lock.json

# True only when folder $1 is a complete install of this lockfile. It compares
# content, because a git checkout changes file times without a content change.
installed_matches() {
  node - "$1" "$lock" frontend/package.json 2>/dev/null <<'JS'
const { readFileSync } = require("fs");
const { isDeepStrictEqual } = require("util");
const [dir, lockFile, manifestFile] = process.argv.slice(2);
const read = (file) => JSON.parse(readFileSync(file, "utf8"));
const wanted = read(lockFile).packages;
const manifest = read(manifestFile);
// npm writes this record last, so a partial npm ci has no record.
const installed = read(`${dir}/.package-lock.json`).packages;
const ok =
  ["dependencies", "devDependencies", "optionalDependencies"].every((key) =>
    isDeepStrictEqual(manifest[key] ?? {}, wanted[""][key] ?? {}),
  ) &&
  // npm leaves out optional packages for other platforms.
  Object.keys(wanted).every((key) => !key || installed[key] || wanted[key].optional) &&
  Object.entries(installed).every(
    ([key, { version, integrity }]) =>
      wanted[key]?.version === version &&
      wanted[key].integrity === integrity &&
      read(`${dir}/${key.slice("node_modules/".length)}/package.json`).version === version,
  );
process.exit(ok ? 0 : 1);
JS
}

# macOS and some Linux file systems copy without using new disk space.
copy=(cp -a --reflink=auto)
[ "$(uname)" = Darwin ] && copy=(cp -cRp)

# Copy node_modules from another worktree with the same lockfile. Never link:
# an edit in one worktree must not change another. The copy gets its real name
# only when it is complete. Git, tsc and ESLint ignore the temporary folder.
copy_install() {
  local tree src tmp=frontend/.node_modules.copy
  rm -rf "$tmp"
  while IFS= read -r tree; do
    src="$tree/frontend/node_modules"
    [ ! -L "$src" ] && cmp -s "$tree/$lock" "$lock" && installed_matches "$src" || continue
    mkdir "$tmp"
    # Check the source again: an npm ci there during the copy makes it partial.
    # Drop tool caches: they can hold results for the files of that worktree.
    if "${copy[@]}" "$src" "$tmp/" && installed_matches "$tmp/node_modules" &&
      installed_matches "$src" && [ ! "$src/.package-lock.json" -nt "$tmp" ] &&
      rm -rf "$tmp"/node_modules/{.cache,.vite} frontend/node_modules && mv "$tmp/node_modules" frontend/; then
      rm -rf "$tmp"
      copied_from="$tree"
      return 0
    fi
    rm -rf "$tmp"
  done < <(git worktree list --porcelain | sed -n 's/^worktree //p')
  return 1
}

# ESLint checks the content hash of each file and of its config in this cache, but
# it finds a file by its full path. So give each path the folder of this worktree.
copy_lint_cache() {
  local cache=.next/cache/eslint.json
  [ -f "$1$cache" ] && [ ! -e "$2$cache" ] || return 0
  mkdir -p "$2.next/cache" && python3 - "$1" "$2" "$cache" <<'PY'
import sys
from pathlib import Path

source, target, cache = sys.argv[1:]
text = Path(source, cache).read_text("utf-8")
partial = Path(target, f"{cache}.tmp")
partial.write_text(text.replace(f'"{source}', f'"{target}'), "utf-8")
partial.replace(Path(target, cache))
PY
}

# Turbopack checks the content of each input against this cache, so an old one is
# safe. Next.js holds .next/lock during a build; a cache copied then is partial.
copy_build_cache() {
  local cache=cache/turbopack tmp="$2/cache/.turbopack.copy"
  [ -d "$1/$cache" ] && [ ! -e "$1/lock" ] && [ ! -e "$2/$cache" ] || return 0
  rm -rf "$tmp"
  mkdir -p "$tmp"
  "${copy[@]}" "$1/$cache" "$tmp/" && [ ! -e "$1/lock" ] && mv "$tmp/turbopack" "$2/cache/"
  rm -rf "$tmp"
}

# Take each cache that this worktree does not have from the first worktree with
# the same lockfile that has it.
copy_caches() {
  local tree
  while IFS= read -r tree; do
    cmp -s "$tree/$lock" "$lock" || continue
    # tsc checks each file hash in this cache, so an old one is safe.
    [ -f frontend/tsconfig.tsbuildinfo ] ||
      cp "$tree/frontend/tsconfig.tsbuildinfo" frontend/ 2>/dev/null
    copy_lint_cache "$tree/frontend/" "$ROOT/frontend/"
    copy_build_cache "$tree/frontend/.next" frontend/.next
  done < <(git worktree list --porcelain | sed -n 's/^worktree //p')
}

copy_start=$SECONDS
if [ -L frontend/node_modules ]; then
  record FAIL "npm ci" "frontend/node_modules is a symlink; remove it and run again"
elif installed_matches frontend/node_modules; then
  record OK "npm ci" "node_modules matches lockfile, skipped"
elif copy_install; then
  record OK "npm ci" "copied node_modules from $copied_from, $((SECONDS - copy_start))s"
else
  timed "npm ci" bash -c "cd frontend && npm ci --no-audit --no-fund --loglevel=error"
fi
copy_caches

# --- Services ----------------------------------------------------------------
pg_up=0
if have pg_isready && pg_isready -q -h localhost -p 5432; then
  pg_up=1
  record OK postgres ":5432 accepts connections"
else
  record WARN postgres ":5432 not reachable — start Postgres (brew services start postgresql@16)"
fi

if curl -fsS -m 3 http://localhost:4000/health/liveliness >/dev/null 2>&1; then
  record OK litellm ":4000 is up"
else
  record WARN litellm ":4000 not reachable — LLM features off; run: cd deploy/litellm && docker compose up -d"
fi

# --- Database ----------------------------------------------------------------
db_state="$(env_state backend/.env REMOTE_DB_URL)"
if [ "$db_state" != set ]; then
  record SKIP migrations "REMOTE_DB_URL is $db_state"
elif [ "$pg_up" -eq 0 ]; then
  record SKIP migrations "Postgres not reachable"
else
  timed migrations bash -c "cd backend && uv run --no-sync --env-file .env alembic upgrade head"
fi

# --- i18n --------------------------------------------------------------------
timed "i18n check" python3 scripts/generate_i18n.py --check

finish
