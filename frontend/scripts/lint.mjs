/**
 * Run the lint checks in parallel. Exits 1 when any of them fails.
 *
 * ESLint runs in two passes (see `eslint.config.mjs`). Only the pass whose rules
 * read one file at a time uses a cache. The cache is in `.next/` and not in
 * `node_modules/`, because worktrees can share one `node_modules/`.
 */

import { spawn } from "node:child_process";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const eslint = join(
  dirname(createRequire(import.meta.url).resolve("eslint/package.json")),
  "bin/eslint.js",
);

const run = (args, env) =>
  new Promise((resolve) => {
    spawn(process.execPath, args, { cwd: root, env: { ...process.env, ...env }, stdio: "inherit" })
      .on("error", () => resolve(false))
      .on("close", (code) => resolve(code === 0));
  });

const cache = ["--cache", "--cache-strategy", "content", "--cache-location", ".next/cache/eslint/"];
const passed = await Promise.all([
  run([eslint, "."], { LINT_PASS: "typed" }),
  run([eslint, ".", "--concurrency", "2", ...cache], { LINT_PASS: "cached" }),
  run(["scripts/check-module-scope-i18n.mjs"]),
]);

process.exitCode = passed.every(Boolean) ? 0 : 1;
