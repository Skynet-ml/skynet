import assert from "node:assert/strict";
import { Module, registerHooks } from "node:module";
import path from "node:path";
import { after, afterEach, beforeEach, it, mock } from "node:test";
import * as React from "react";
import { createJiti } from "jiti";
import { JSDOM } from "jsdom";

// The view pulls in a skeleton stylesheet that Node cannot load.
registerHooks({
  load: (url, context, next) =>
    url.endsWith(".css")
      ? { format: "module", source: "", shortCircuit: true }
      : next(url, context),
});
const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
const { window: win } = dom;
class NoopObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
}
Object.assign(globalThis, {
  React,
  window: win,
  self: win,
  document: win.document,
  HTMLElement: win.HTMLElement,
  SVGElement: win.SVGElement,
  Element: win.Element,
  Node: win.Node,
  Event: win.Event,
  CustomEvent: win.CustomEvent,
  KeyboardEvent: win.KeyboardEvent,
  MouseEvent: win.MouseEvent,
  customElements: win.customElements,
  MutationObserver: win.MutationObserver,
  ResizeObserver: NoopObserver,
  IntersectionObserver: NoopObserver,
  requestAnimationFrame: win.requestAnimationFrame.bind(win),
  cancelAnimationFrame: win.cancelAnimationFrame.bind(win),
  getComputedStyle: win.getComputedStyle.bind(win),
  IS_REACT_ACT_ENVIRONMENT: true,
});
const matchMedia = (media: string) => ({
  matches: false,
  media,
  addEventListener() {},
  removeEventListener() {},
});
Object.assign(globalThis, { matchMedia });
Object.assign(win, {
  matchMedia,
  // The view uses window timers; route them to the globals the tests mock.
  setTimeout: (fn: () => void, ms?: number) => globalThis.setTimeout(fn, ms),
  clearTimeout: (timer?: NodeJS.Timeout) => globalThis.clearTimeout(timer),
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: win.navigator });
after(() => win.close());

const jiti = createJiti(import.meta.url, {
  jsx: true,
  alias: { "@/": `${path.join(process.cwd(), "src")}/` },
});
function stub(id: string, exports: Record<string, unknown>) {
  const resolved = jiti.resolve(id);
  const module = new Module(resolved);
  module.exports = exports;
  module.loaded = true;
  jiti.cache[resolved] = module;
}
stub("next/navigation", {
  useParams: () => ({ id: "run-1" }),
  usePathname: () => "/optimizations/run-1",
  useRouter: () => ({ push: () => {} }),
  useSearchParams: () => new URLSearchParams("tab=logs"),
});
stub("next-auth/react", { useSession: () => ({ data: null, status: "authenticated" }) });
// The other tabs are not under test and load most of the app.
for (const name of [
  "BestVersionTab",
  "CodeTab",
  "ConfigTab",
  "ContinuousTab",
  "OverviewTab",
  "RunCostChip",
  "ShareDialog",
  "UsageTab",
]) {
  stub(`./${name}`, { [name]: () => null });
}
let shownLogs = 0;
stub("./LogsTab", {
  LogsTab: ({ logs }: { logs: unknown[] }) => {
    shownLogs = logs.length;
    return null;
  },
});
const { OptimizationDetailView } = await jiti.import<{
  OptimizationDetailView: React.ComponentType;
}>("./OptimizationDetailView");
const { createRoot } = await import("react-dom/client");

/** One open SSE response the test writes to. */
class Sse {
  private controller!: ReadableStreamDefaultController<Uint8Array>;
  readonly response = new Response(
    new ReadableStream<Uint8Array>({ start: (controller) => void (this.controller = controller) }),
  );
  send(event: string, data: unknown, id?: number) {
    const head = id === undefined ? "" : `id: ${id}\n`;
    this.controller.enqueue(
      new TextEncoder().encode(`${head}event: ${event}\ndata: ${JSON.stringify(data)}\n\n`),
    );
  }
  close() {
    this.controller.close();
  }
}

let detailCalls = 0;
let logStreamUp = true;
let status = "running";
let runStream: Sse;
let logStream: Sse;
globalThis.fetch = async (input) => {
  const { pathname } = new URL(String(input), "https://example.test");
  if (pathname.endsWith("/run-1/logs/stream")) {
    if (!logStreamUp) throw new TypeError("fetch failed");
    return (logStream = new Sse()).response;
  }
  if (pathname.endsWith("/run-1/stream")) return (runStream = new Sse()).response;
  if (pathname.endsWith("/optimizations/run-1")) {
    detailCalls += 1;
    return Response.json({
      optimization_id: "run-1",
      optimization_type: "blackbox",
      status,
      logs: [],
      progress_events: [],
      latest_metrics: {},
    });
  }
  return Response.json({}, { status: 404 });
};

const settle = () =>
  React.act(async () => {
    for (let i = 0; i < 10; i += 1) await new Promise((resolve) => setImmediate(resolve));
  });
async function pass(ms: number) {
  await React.act(async () => mock.timers.tick(ms));
  await settle();
}
let logs = 0;
let progress = 0;
/** One tick of the run stream; `grow` rows also arrive on the log stream while it is up. */
async function tick({ grow = 0, progressed = false, ms = 2000 } = {}) {
  await React.act(async () => mock.timers.tick(ms));
  if (progressed) progress += 1;
  for (let i = 0; i < grow; i += 1) {
    logs += 1;
    if (logStreamUp) logStream.send("logs", { entries: [{ id: logs, message: "line" }] }, logs);
  }
  runStream.send("message", { status, log_count: logs, progress_count: progress });
  await settle();
}

let unmount = async () => {};
let now = 1_000_000;
beforeEach(async () => {
  // Each test starts later than the one before, so no GET answer is still cached.
  now += 1_000_000;
  mock.timers.enable({ apis: ["setTimeout", "setInterval", "Date"], now });
  detailCalls = logs = progress = shownLogs = 0;
  logStreamUp = true;
  status = "running";
  const root = createRoot(document.createElement("div"));
  unmount = () => React.act(async () => root.unmount());
  await React.act(async () => root.render(React.createElement(OptimizationDetailView)));
  await settle();
  assert.equal(detailCalls, 1, "the first load");
  detailCalls = 0;
});
afterEach(async () => {
  await unmount();
  mock.timers.reset();
});

void it("logs that the live stream delivers refetch the run each 15 s, not each tick", async () => {
  for (let i = 0; i < 60; i += 1) await tick({ grow: 1 });
  console.log(`detail requests in 120 s of log lines, log stream live: ${detailCalls}`);
  assert.equal(shownLogs, 60, "every line shows at once");
  assert.ok(detailCalls >= 7 && detailCalls <= 8, `${detailCalls} requests`);
});

void it("a run with no log stream still refetches 3 s after log growth", async () => {
  logStreamUp = false;
  logStream.close();
  await settle();
  await tick({ grow: 1 });
  await pass(2900);
  assert.equal(detailCalls, 0);
  await pass(100);
  assert.equal(detailCalls, 1);
});

void it("a stream that drops restarts a waiting refetch on the 3 s delay", async () => {
  await tick({ grow: 1 });
  await pass(4000);
  assert.equal(detailCalls, 0);
  logStreamUp = false;
  logStream.close();
  await settle();
  await pass(3000);
  assert.equal(detailCalls, 1);
  await pass(30_000);
  assert.equal(detailCalls, 1, "the 15 s timer is gone");
});

void it("a stream that drops again and again does not push the 3 s refetch back", async () => {
  await tick({ grow: 1 });
  for (let i = 0; i < 4; i += 1) {
    logStream.close();
    await settle();
    await pass(1000);
  }
  assert.equal(detailCalls, 1);
});

void it("progress, a status change and the end of the run refetch at once", async () => {
  await tick({ progressed: true });
  assert.equal(detailCalls, 1);
  status = "success";
  await tick({ grow: 1 });
  assert.equal(detailCalls, 2);
  runStream.send("done", { status });
  await settle();
  assert.equal(detailCalls, 3);
  await pass(60_000);
  assert.equal(detailCalls, 3, "no refetch waits after the run is over");
});
