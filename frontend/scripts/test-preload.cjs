// `npm run test:unit` loads this file into the test runner and, through
// NODE_OPTIONS, into each process that a test starts.
//
// The .tsx tests run in jiti children, which load packages with no tree
// shaking. Three package indexes load about 15,000 files in each child for one
// function each. Point jiti at the file in the same package that defines that
// function. The tests still run the real code. A test that needs another export
// of these packages gets `undefined` and fails: widen the entry then.
const { createRequire } = require("node:module");
const path = require("node:path");

const modules = path.join(__dirname, "../node_modules");
const entries = {
  "@lobehub/ui": path.join(modules, "@lobehub/ui/es/Flex/index.mjs"), // Center
  // captureException, from the copy of @sentry/core that @sentry/nextjs uses.
  "@sentry/nextjs": createRequire(path.join(modules, "@sentry/nextjs/package.json")).resolve(
    "@sentry/core",
  ),
  "antd-style": path.join(modules, "antd-style/lib/hooks/useThemeMode.js"), // useThemeMode
};

const preload = `--require ${JSON.stringify(__filename)}`;
if (!process.env.NODE_OPTIONS?.includes(preload)) {
  process.env.NODE_OPTIONS = [process.env.NODE_OPTIONS, preload].filter(Boolean).join(" ");
}

if (process.env.JITI_ALIAS) {
  process.env.JITI_ALIAS = JSON.stringify({ ...entries, ...JSON.parse(process.env.JITI_ALIAS) });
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
  const internals = require("react")
    .__CLIENT_INTERNALS_DO_NOT_USE_OR_WARN_USERS_THEY_CANNOT_UPGRADE;
  if (internals) {
    Object.defineProperty(internals, "recentlyCreatedOwnerStacks", { get: () => 1e4, set() {} });
  }
}
