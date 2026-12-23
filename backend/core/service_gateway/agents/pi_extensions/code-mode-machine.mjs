/**
 * The worker thread that runs the scripts of a chat in one QuickJS WebAssembly machine (code mode).
 *
 * The machine stays between scripts, so their variables stay too. After each script its memory is
 * packed, and the backend keeps it for the chat's next turn, which has a new process. A script is
 * untrusted: only text leaves the machine, and every wait for it has an end.
 *
 * In: `load`, `tools`, `run`, `settle`, `stop`. Out: `ready`, `call`, `output`, `returned`, `done`.
 */
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { parentPort, workerData } from "node:worker_threads";
import { gunzipSync, gzipSync } from "node:zlib";

import { createParser, prepare } from "./code-mode-script.mjs";

const { quickjs, wasmPath, jiti, memoryBytes, stateBytes, stopFlag } = workerData;
const { QuickJS } = await import(quickjs);
const { createJiti } = await import(jiti);

// How long the leftover jobs of a stopped script may take before the machine goes back to its last state.
const DRAIN_MS = 1000;
const MAX_REJECTIONS = 5;
// A machine that is fuller than this has no room to start the next script.
const FULL = 0.9;
const API = "skynet.code-mode";

const prelude = readFileSync(new URL("./code-mode-prelude.js", import.meta.url), "utf8");
const wasmBytes = readFileSync(wasmPath);
const wasm = await WebAssembly.compile(wasmBytes);
// A saved state is the machine's raw memory, so it fits only the build and the prelude that made it.
const key = createHash("sha256").update(wasmBytes).update(prelude).digest("hex").slice(0, 16);
const parse = createParser(createJiti, import.meta.url);

const HINTS = [
  [
    /out of memory/,
    "The variables of all scripts share one memory. Set large ones to undefined, and look for a loop that never ends.",
  ],
  [
    /^ReferenceError: (require|process|fetch|Buffer|module|URL|TextEncoder|structuredClone|Intl) /,
    "The machine has no files, network or modules. Use the tools and the helpers.",
  ],
  [
    /is not iterable|not a function|of undefined|of null/,
    "Print a small sample of a result before you depend on its shape.",
  ],
];

let vm;
let api;
let saved;
let tools = "[]";
let script;
let draining = false;

/** Reports whether the guest code that runs now must stop. */
function expired() {
  if (draining || Atomics.load(stopFlag, 0) === 1) return true;
  return Boolean(script?.since) && script.used + performance.now() - script.since > script.computeMs;
}

const text = (handle) => (handle?.isString ? handle.toString() : "");
const number = (handle) => (handle?.isNumber ? handle.toNumber() : 0);

/** What the inner side can reach. It is refused once its script ended. */
const host = {
  call(id, kind, name, args) {
    const callId = number(id);
    if (!script || script.returned) return;
    script.open.add(callId);
    parentPort.postMessage({
      type: "call",
      run: script.run,
      id: callId,
      kind: text(kind),
      name: text(name),
      args: text(args),
    });
  },
  output(part) {
    if (script) parentPort.postMessage({ type: "output", run: script.run, part: text(part) });
  },
  timer(id, ms) {
    if (!script || script.returned) return;
    const timerId = number(id);
    const { run } = script;
    clearTimeout(script.timers.get(timerId));
    const fire = () => {
      if (script?.run !== run) return;
      script.timers.delete(timerId);
      enter(() => invoke("fire", timerId));
    };
    script.timers.set(timerId, setTimeout(fire, Math.min(number(ms), 2 ** 31 - 1)));
  },
  clear(id) {
    const timerId = number(id);
    clearTimeout(script?.timers.get(timerId));
    script?.timers.delete(timerId);
  },
  returned(report) {
    if (script && !script.returned) end(JSON.parse(text(report)));
  },
};

const options = {
  wasm,
  memoryLimit: memoryBytes,
  interruptHandler: expired,
  onUnhandledRejection(promise, reason, isHandled) {
    const pointer = vm._getExports().qjs_get_value_ptr(promise.ptr);
    if (isHandled) script?.rejections.delete(pointer);
    else if (script && script.rejections.size < MAX_REJECTIONS) script.rejections.set(pointer, reason.dup());
  },
};

/** Calls one function of the inner side with text or numbers. */
function invoke(name, ...args) {
  return vm.withScope(() => {
    const handles = args.map((arg) =>
      typeof arg === "number" ? vm.newNumber(arg) : typeof arg === "string" ? vm.newString(arg) : arg,
    );
    const result = vm.callFunction(api.getProp(name), vm.undefined, ...handles);
    return result.isString ? result.toString() : undefined;
  });
}

/** Makes a new machine, or one from a saved state. */
async function open(state) {
  vm = undefined;
  if (state) {
    vm = await QuickJS.restore(
      QuickJS.deserializeSnapshot(gunzipSync(state, { maxOutputLength: memoryBytes * 2 })),
      options,
    );
    for (const [name, run] of Object.entries(host)) vm.registerHostCallback(name, wrap(run));
    api = vm.getProp(vm.global, vm.newSymbolFor(API));
  } else {
    vm = await QuickJS.create(options);
    const functions = vm.newObject();
    for (const [name, run] of Object.entries(host)) vm.setProp(functions, name, vm.newFunction(name, wrap(run)));
    api = vm.callFunction(vm.evalCode(prelude, "prelude.js"), vm.undefined, functions);
    // A symbol, so that the restored machine finds it and no script meets it by accident.
    vm.defineProp(vm.global, vm.newSymbolFor(API), api, { writable: false, enumerable: false, configurable: false });
  }
  saved = state;
  invoke("setTools", tools);
}

const wrap =
  (run) =>
  (...args) => {
    run(...args);
    return vm.undefined;
  };

/** Runs guest code and the jobs that follow from it, on the script's own computing time. */
function enter(work) {
  if (!script || script.finishing) return;
  script.since = performance.now();
  try {
    work();
    runJobs();
  } catch (error) {
    // The machine could not start the script or its next step, for example with no memory left.
    if (!script.returned && !expired())
      end({ error: { name: error.name, message: error.message, stack: error.stack ?? "" } });
  }
  const tooLong = expired();
  script.used += performance.now() - script.since;
  script.since = 0;
  if (tooLong) return void abandon(Atomics.load(stopFlag, 0) === 1 ? "stopped" : "compute");
  if (!script.returned && script.open.size === 0 && script.timers.size === 0)
    end({ error: { name: "", message: "The script waits for a promise that nothing can settle.", stack: "" } });
  if (script.returned && script.open.size === 0) void finish();
}

function runJobs() {
  const exports = vm._getExports();
  while (exports.qjs_is_job_pending() && !expired())
    if (exports.qjs_execute_pending_job() < 0) vm.getException().dispose();
}

/** Notes the script's result. Calls that already run may still end after it. */
function end(report) {
  script.returned = report;
  for (const timer of script.timers.values()) clearTimeout(timer);
  script.timers.clear();
  parentPort.postMessage({ type: "returned", run: script.run });
}

/** Ends a script that must stop now, and leaves a machine that the next script can use. */
async function abandon(why) {
  if (script.finishing) return;
  if (!script.returned) end({ error: { name: "", message: "", stack: "" }, stopped: why });
  const limit = performance.now() + DRAIN_MS;
  const exports = vm._getExports();
  draining = true;
  try {
    while (exports.qjs_is_job_pending() && performance.now() < limit)
      if (exports.qjs_execute_pending_job() < 0) vm.getException().dispose();
    script.reset = Boolean(exports.qjs_is_job_pending());
  } catch {
    script.reset = true;
  }
  draining = false;
  await finish();
}

/** Words an error with the model's own line. */
function describe({ name, message, stack, inner = [] }) {
  const lines = [name ? `${name}: ${message}` : message];
  const place = new RegExp(`${script.run}\\.js:(\\d+):(\\d+)`).exec(stack);
  if (place) {
    const { line, column, code } = script.locate(Number(place[1]), Number(place[2]));
    lines.push(`At line ${line}, column ${column}: ${code}`);
  }
  for (const item of inner) lines.push(`Caused by: ${item}`);
  for (const [pattern, hint] of HINTS) if (pattern.test(lines[0])) lines.push(`Hint: ${hint}`);
  return lines.join("\n");
}

/** Sends the script's end and the machine's new state. */
async function finish() {
  if (script.finishing) return;
  script.finishing = true;
  const { run, returned, names, rejections, used } = script;
  const report = {
    stopped: returned.stopped,
    value: returned.value,
    unset: [],
    rejections: [],
  };
  if (returned.error && !returned.stopped) report.error = describe(returned.error);
  // Null when it is too large to keep, and undefined when there is none.
  let state = null;
  Atomics.store(stopFlag, 0, 0);
  // The two short calls below must not run into the used-up time of the script.
  script.since = 0;
  try {
    if (script.reset) throw new Error("The machine did not come to rest.");
    report.console = invoke("wrote") === "true";
    report.unset = JSON.parse(invoke("unset", JSON.stringify(names)));
    report.rejections = [...rejections.values()].map((reason) => invoke("reason", reason));
    vm.runGC();
    if (vm.getMemoryUsage().mallocSize > memoryBytes * FULL)
      throw new Error("The machine has no room for a next script.");
    const snapshot = QuickJS.serializeSnapshot(vm.snapshot());
    if (snapshot.length <= memoryBytes * 2) {
      state = gzipSync(snapshot, { level: 1 });
      saved = state;
    }
  } catch {
    // The variables of this script are lost. Those of the scripts before it come back, and with
    // them the old console and the old values of the names that this script did not set.
    await open(saved);
    report.console = false;
    report.unset = [];
    report.reset = script.reset ? "stop" : "memory";
    state = saved;
  }
  script = undefined;
  parentPort.postMessage({
    type: "done",
    run,
    report,
    computeMs: Math.round(used),
    state: state?.length > stateBytes ? null : state,
  });
}

function start({ run, code, computeMs }) {
  const guarded = new Set(JSON.parse(invoke("guarded")));
  const prepared = prepare(code, parse, guarded);
  if (prepared.error) {
    const report = { error: prepared.error, unset: [], rejections: [] };
    parentPort.postMessage({ type: "done", run, report, computeMs: 0 });
    return;
  }
  const { unset, plain, locate } = prepared;
  script = {
    run,
    locate,
    computeMs,
    names: unset,
    open: new Set(),
    timers: new Map(),
    rejections: new Map(),
    used: 0,
    since: 0,
  };
  enter(() => {
    invoke("reset");
    invoke("declare", JSON.stringify({ unset, plain }));
    vm.evalCode(prepared.code, `${run}.js`).consume((result) => invoke("follow", result));
  });
}

const handlers = {
  async load({ state, stateKey }) {
    let restored = false;
    if (state && stateKey === key) {
      try {
        await open(Buffer.from(state));
        restored = true;
      } catch {
        // A damaged state is the same as none.
      }
    }
    if (!restored) await open(undefined);
    parentPort.postMessage({ type: "ready", restored, key });
  },
  tools({ list }) {
    tools = JSON.stringify(list);
    invoke("setTools", tools);
  },
  run: start,
  settle({ run, id, reply }) {
    if (script?.run === run && script.open.delete(id)) enter(() => invoke("settle", id, reply));
  },
  stop({ run }) {
    if (script?.run === run) void abandon("stopped");
  },
};

// One at a time: a message must not reach the machine while an earlier one still changes it.
let last = Promise.resolve();
parentPort.on("message", (message) => {
  last = last
    .then(() => handlers[message.type](message))
    .catch((error) => {
      // A script that could not start still needs its end; anything else here ends with the process.
      if (message.type !== "run") throw error;
      const report = {
        error: `The machine could not start the script: ${error.message}`,
        unset: [],
        rejections: [],
      };
      parentPort.postMessage({ type: "done", run: message.run, report, computeMs: 0 });
    });
});
