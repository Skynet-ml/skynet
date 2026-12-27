// `frontend_unit` loads this file into each Node process of the unit tests.
//
// React's development build records profiling data that no test reads: a
// performance entry for each render, and a stack trace and a task for each new
// element. In the client tests that is about a fifth of the CPU time. React
// itself skips the entries without `console.timeStamp` and the tasks without
// `console.createTask`. It also makes no more stack traces after 10,000 elements
// in a second: say that this limit is reached. All warnings and checks of the
// development build stay on.
const Module = require("node:module");

delete console.timeStamp;
delete console.createTask;

const internalsKey = "__CLIENT_INTERNALS_DO_NOT_USE_OR_WARN_USERS_THEY_CANNOT_UPGRADE";
const load = Module._load;
Module._load = function (...args) {
  const loaded = load.apply(this, args);
  // Node warns when code reads a missing key of a half-loaded module, so look first.
  const internals = loaded && Object.hasOwn(loaded, internalsKey) && loaded[internalsKey];
  if (internals && Object.getOwnPropertyDescriptor(internals, "recentlyCreatedOwnerStacks")?.writable) {
    Object.defineProperty(internals, "recentlyCreatedOwnerStacks", { get: () => Infinity, set() {} });
  }
  return loaded;
};
