// `npm run test:unit` loads this file into the test runner and, through
// NODE_OPTIONS, into each process that a test starts.
//
// The .tsx tests run in jiti children, which load packages with no tree
// shaking. Three package indexes load about 15,000 files in each child for one
// function each. Point jiti at the file in the same package that defines that
// function. The tests still run the real code. A test that needs another export
// of these packages gets `undefined` and fails: widen the entry then.
//
// The other heavy packages come from one bundle, see build-test-pack.mjs. The bundle follows the installed
// versions. After a change by hand in node_modules, delete the cache folder.
const { spawnSync } = require("node:child_process");
const { createHash } = require("node:crypto");
const fs = require("node:fs");
const { createRequire } = require("node:module");
const path = require("node:path");

const modules = path.join(__dirname, "../node_modules");
const source = path.join(__dirname, "../src");
const cache = path.join(modules, ".cache/skynet-tests");
const entries = {
  "@lobehub/ui": path.join(modules, "@lobehub/ui/es/Flex/index.mjs"), // Center
  // captureException, from the copy of @sentry/core that @sentry/nextjs uses.
  "@sentry/nextjs": createRequire(path.join(modules, "@sentry/nextjs/package.json")).resolve(
    "@sentry/core",
  ),
  "antd-style": path.join(modules, "antd-style/lib/hooks/useThemeMode.js"), // useThemeMode
};

// Import prefixes to pack. An entry matches itself and the paths below it.
const packed = [
  "@lobehub/icons",
  "@phosphor-icons/react/dist",
  "@radix-ui/react-direction",
  "@sentry/nextjs",
  "jsdom",
  "markdown-it",
  "motion",
  "next/dist/shared/lib",
  "next/dynamic",
  "next/link",
  "next/navigation",
  "prosemirror-commands",
  "prosemirror-history",
  "prosemirror-inputrules",
  "prosemirror-keymap",
  "prosemirror-markdown",
  "prosemirror-model",
  "prosemirror-schema-list",
  "prosemirror-state",
  "prosemirror-view",
  "radix-ui",
  "react-dom",
  "react-markdown",
  "recharts",
  "remark-gfm",
  "remark-parse",
  "typescript",
  "unified",
];

const hash = (...parts) => {
  const sum = createHash("sha256");
  for (const part of parts) sum.update(part).update("\0");
  return sum.digest("hex").slice(0, 16);
};

const covers = (prefix) => (name) => name === prefix || name.startsWith(`${prefix}/`);

/** Return the folder of the bundle for these inputs, and build it on the first use. */
function buildPack(input) {
  const builder = path.join(__dirname, "build-test-pack.mjs");
  const installed = fs.readFileSync(path.join(modules, ".package-lock.json"));
  const out = path.join(cache, `pack-${hash(fs.readFileSync(builder), input, installed)}`);
  if (fs.existsSync(out)) {
    // Another run removes a folder that nobody used for a day.
    fs.utimesSync(out, new Date(), new Date());
    return out;
  }
  // The rename publishes a complete folder, so a parallel run never reads half of one.
  const work = `${out}.${process.pid}`;
  try {
    fs.mkdirSync(work, { recursive: true });
    const built = spawnSync(process.execPath, [builder, work], { input, encoding: "utf8" });
    if (built.status !== 0) throw new Error(built.stderr);
    if (!fs.existsSync(out)) fs.renameSync(work, out);
  } finally {
    fs.rmSync(work, { recursive: true, force: true });
  }
  const dayAgo = Date.now() - 24 * 60 * 60 * 1000;
  for (const name of fs.readdirSync(cache)) {
    const old = path.join(cache, name);
    if (old !== out && fs.statSync(old).mtimeMs < dayAgo) {
      fs.rmSync(old, { recursive: true, force: true });
    }
  }
  return out;
}

/** Bundle the packages that src imports, and return the alias of each one. */
function packAliases() {
  const names = new Set();
  for (const file of fs.readdirSync(source, { recursive: true })) {
    if (!/\.tsx?$/.test(file)) continue;
    const text = fs.readFileSync(path.join(source, file), "utf8");
    for (const [, name] of text.matchAll(/\b(?:from|import)\s*\(?\s*["']([@a-z][^"']*)["']/g)) {
      if (packed.some((prefix) => covers(prefix)(name))) names.add(name);
    }
  }
  const specifiers = [...names].sort();
  const input = JSON.stringify({ specifiers, entries });
  const out = buildPack(input);
  return Object.fromEntries(
    packed
      .filter((prefix) => specifiers.some(covers(prefix)))
      .map((prefix) => [prefix, path.join(out, "modules", prefix)]),
  );
}

const preload = `--require ${JSON.stringify(__filename)}`;
if (!process.env.NODE_OPTIONS?.includes(preload)) {
  process.env.NODE_OPTIONS = [process.env.NODE_OPTIONS, preload].filter(Boolean).join(" ");
}

// The test runner builds the files once, and its children read the aliases from the environment.
if (process.execArgv.includes("--test") && !process.env.SKYNET_TEST_ALIASES) {
  const aliases = { ...entries };
  try {
    Object.assign(aliases, packAliases());
  } catch (error) {
    // The tests give the same results without the bundle, only slower.
    console.warn(
      `The package bundle is not available, so the tests use more CPU: ${error.message}`,
    );
  }
  process.env.SKYNET_TEST_ALIASES = JSON.stringify(aliases);
}

if (process.env.JITI_ALIAS) {
  process.env.JITI_ALIAS = JSON.stringify({
    ...(process.env.SKYNET_TEST_ALIASES ? JSON.parse(process.env.SKYNET_TEST_ALIASES) : entries),
    ...JSON.parse(process.env.JITI_ALIAS),
  });
}

// React's development build reports each render and element to the browser
// profiler when these two functions exist. Nobody reads that data in a test,
// and Node keeps every report in memory. React works the same without them.
delete console.timeStamp;
delete console.createTask;

// It also records a stack for each new element, up to 10,000 each second, only
// for the owner stacks of its warnings. Report that the limit is reached, as
// React does. The tests start their .tsx files with JITI_ALIAS.
if (process.env.JITI_ALIAS) {
  const internals =
    require("react").__CLIENT_INTERNALS_DO_NOT_USE_OR_WARN_USERS_THEY_CANNOT_UPGRADE;
  if (internals) {
    Object.defineProperty(internals, "recentlyCreatedOwnerStacks", { get: () => 1e4, set() {} });
  }
}

// A page test sets its own `fetch`.
if (process.env.JITI_ALIAS) {
  const answerWatches = require("./test-watch-fetch.cjs");
  let current = globalThis.fetch;
  Object.defineProperty(globalThis, "fetch", {
    configurable: true,
    get: () => current,
    set: (own) => void (current = typeof own === "function" ? answerWatches(own) : own),
  });
}
