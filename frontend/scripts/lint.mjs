/**
 * Run the lint checks in parallel. Exits 1 when any of them fails.
 *
 * ESLint keeps the result of each unchanged file. The cache is in `.next/` and
 * not in `node_modules/`, because worktrees can share one `node_modules/`.
 * oxlint runs the rule that needs type information on every file, each time.
 */

import { spawn } from "node:child_process";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const require = createRequire(import.meta.url);
const bin = (name) => {
  const manifest = require.resolve(`${name}/package.json`);
  return join(dirname(manifest), require(manifest).bin[name]);
};

const run = (args) =>
  new Promise((resolve) => {
    spawn(process.execPath, args, { cwd: root, stdio: "inherit" })
      .on("error", () => resolve(false))
      .on("close", (code) => resolve(code === 0));
  });

// A file and not a folder: ESLint names a file in a folder after the worktree path,
// so `just setup` could not copy the cache to a new worktree.
const cache = [
  "--cache",
  "--cache-strategy",
  "content",
  "--cache-location",
  ".next/cache/eslint.json",
];
const passed = await Promise.all([
  // With a full cache, ESLint warns that two workers are not needed.
  run([
    "--disable-warning=ESLintPoorConcurrencyWarning",
    bin("eslint"),
    ".",
    "--concurrency",
    "2",
    ...cache,
  ]),
  run([bin("oxlint"), "src"]),
  run(["scripts/check-module-scope-i18n.mjs"]),
]);

process.exitCode = passed.every(Boolean) ? 0 : 1;
