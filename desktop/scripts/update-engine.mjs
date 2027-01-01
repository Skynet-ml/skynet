#!/usr/bin/env node
// Check a new T3 version before the app ships it. Read docs/local-engine.md first.
//
//   npm run update:engine -- --workspace <folder> --commit <T3 commit or tag> [--adapter <folder>]
//
// The workspace holds t3/repo.git (a T3 clone), node/ (an unpacked Node release and tools/bin/pnpm)
// and home/ (an empty home folder, so no step sees the user's accounts or settings).
// The new version goes to t3/<commit> in the workspace. The command changes no pin:
// it exits with 1 and a list when T3 has a new, changed or removed feature, or when a check fails.
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { parseArgs } from "node:util";
import { DEFAULT_ADAPTER, readPin } from "./engine-bundle.mjs";

const { values } = parseArgs({ options: { workspace: { type: "string" }, commit: { type: "string" }, adapter: { type: "string" } } });
if (!values.workspace || !values.commit || values.commit.startsWith("-")) {
  console.error("usage: update-engine.mjs --workspace <folder> --commit <T3 commit or tag> [--adapter <folder>]");
  process.exit(2);
}
const workspace = path.resolve(values.workspace);
const adapter = path.resolve(values.adapter ?? DEFAULT_ADAPTER);
const repo = path.join(workspace, "t3", "repo.git");
const nodeFolder = fs.readdirSync(path.join(workspace, "node")).find((name) => name.startsWith("node-v") && name.endsWith(`-${process.platform}-${process.arch}`));
if (!nodeFolder) throw new Error(`${workspace}/node has no Node release for this computer`);
const nodeBin = path.join(workspace, "node", nodeFolder, "bin");
const home = path.join(workspace, "home");
const env = {
  HOME: home,
  TMPDIR: path.join(home, "tmp"),
  XDG_CACHE_HOME: path.join(home, ".cache"),
  PATH: [nodeBin, path.join(workspace, "node", "tools", "bin"), "/usr/bin", "/bin", "/usr/sbin", "/sbin"].join(":"),
  SHELL: "/bin/sh",
  LANG: "en_US.UTF-8",
  CI: "1",
  npm_config_store_dir: path.join(workspace, "node", "store"),
  npm_config_cache: path.join(workspace, "node", "npmcache"),
};
fs.mkdirSync(env.TMPDIR, { recursive: true });

/** Run a step with its output on screen. Returns true when it passed. */
function passes(title, cwd, command, ...args) {
  console.log(`\n== ${title}`);
  return spawnSync(command, args, { cwd, env, stdio: "inherit" }).status === 0;
}

function must(title, cwd, command, ...args) {
  if (!passes(title, cwd, command, ...args)) {
    console.error(`\nSTOP: ${title} failed. The app still ships T3 ${readPin().t3Commit}.`);
    process.exit(1);
  }
}

const resolve = () => spawnSync("git", ["-C", repo, "rev-parse", "--verify", "--quiet", `${values.commit}^{commit}`], { encoding: "utf8", env }).stdout.trim();

// A commit that is already here needs no network. A tag can move, so it is fetched each time.
if (!/^[0-9a-f]{40}$/.test(values.commit) || !resolve()) {
  must("fetch T3", workspace, "git", "-C", repo, "fetch", "origin", "+refs/heads/main:refs/remotes/origin/main", "--tags");
}
const commit = resolve();
if (!commit) {
  console.error(`T3 has no commit ${values.commit}`);
  process.exit(1);
}
const checkout = path.join(workspace, "t3", commit);
if (!fs.existsSync(checkout)) must("make the folder of the new version", workspace, "git", "-C", repo, "worktree", "add", "--detach", checkout, commit);
if (!fs.existsSync(path.join(checkout, "apps", "server", "dist", "bin.mjs"))) {
  must("install T3's packages", checkout, "pnpm", "install", "--frozen-lockfile");
  must("build the T3 server", path.join(checkout, "apps", "server"), "pnpm", "run", "build:bundle");
}

const link = (folder) => ["sh", "scripts/link-t3.sh", folder];
const linkFile = path.join(adapter, "node_modules", ".t3-checkout");
const before = fs.existsSync(linkFile) ? fs.readFileSync(linkFile, "utf8").trim() : null;
must("link the adapter to the new version", adapter, ...link(checkout));
// Every check runs, so one run shows the full list of work.
const failed = [
  passes("features: new, changed and removed", adapter, "node", "parity/check.ts", checkout) || "T3 has features without a decision (see NEW, CHANGED and REMOVED above)",
  passes("types", adapter, "sh", "scripts/typecheck.sh") || "the adapter does not match T3's types",
  passes("adapter tests", adapter, "npm", "test", "--silent") || "an adapter test failed",
].filter((result) => result !== true);

if (failed.length) {
  if (before && fs.existsSync(before)) passes("link the adapter to the old version again", adapter, ...link(before));
  console.error(`\nSTOP: do not ship T3 ${commit}.\n${failed.map((line) => `- ${line}`).join("\n")}\nThe app still ships T3 ${readPin().t3Commit}.`);
  process.exit(1);
}
const needs = JSON.parse(fs.readFileSync(path.join(checkout, "apps", "server", "package.json"), "utf8")).engines?.node;
console.log(`\nAll checks passed for T3 ${commit}. It needs Node ${needs}; the app ships ${readPin().nodeVersion}.
Now put this commit in desktop/engine/pin.json (a new Node version also needs new nodeSha256 values) and build the bundle from ${checkout}.`);
