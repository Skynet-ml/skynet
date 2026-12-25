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
let tab = "logs";
stub("next/navigation", {
  useParams: () => ({ id: "run-1" }),
  usePathname: () => "/optimizations/run-1",
  useRouter: () => ({ push: () => {} }),
  useSearchParams: () => new URLSearchParams({ tab }),
});
stub("next-auth/react", { useSession: () => ({ data: null, status: "authenticated" }) });
// The other tabs are not under test and load most of the app.
for (const name of [
  "BestVersionTab",
  "CodeTab",
  "ConfigTab",
  "ContinuousTab",
  "LogsTab",
  "OverviewTab",
  "RunCostChip",
  "ShareDialog",
]) {
  stub(`./${name}`, { [name]: () => null });
}
const { OptimizationDetailView } = await jiti.import<{
  OptimizationDetailView: React.ComponentType;
}>("./OptimizationDetailView");
const { STORAGE_CHANGED_EVENT } = await jiti.import<{ STORAGE_CHANGED_EVENT: string }>(
  "@/shared/lib/api",
);
// The view sends this event together with the quota toast.
let quotaNotices = 0;
win.addEventListener(STORAGE_CHANGED_EVENT, () => void (quotaNotices += 1));
const { createRoot } = await import("react-dom/client");

let visibility = "visible";
Object.defineProperty(document, "visibilityState", { configurable: true, get: () => visibility });

type Stream = ReadableStreamDefaultController<Uint8Array>;
/** The open streams by path, and every request for the run. */
const open = new Map<string, Stream>();
let sent: string[] = [];
let run = { status: "running", logs: [] as { id: number; event?: string }[] };
globalThis.fetch = async (input, init) => {
  const { pathname, search } = new URL(String(input), "https://example.test");
  if (!pathname.includes("/run-1")) return Response.json({}, { status: 404 });
  const at = pathname.slice(pathname.indexOf("/run-1") + "/run-1".length);
  sent.push(`${at}${search}`);
  if (at.endsWith("stream")) {
    return new Response(
      new ReadableStream<Uint8Array>({
        start(controller) {
          open.set(at, controller);
          init!.signal!.addEventListener("abort", () => {
            if (open.get(at) !== controller) return;
            open.delete(at);
            controller.error(init!.signal!.reason);
          });
        },
      }),
    );
  }
  if (at === "") {
    return Response.json({
      optimization_id: "run-1",
      optimization_type: "blackbox",
      status: run.status,
      logs: run.logs,
      progress_events: [],
      latest_metrics: {},
    });
  }
  return Response.json({}, { status: 404 });
};
const RUN = "/stream";
const LOGS = "/logs/stream";
const count = (prefix: string) => sent.filter((request) => request.startsWith(prefix)).length;

const settle = () =>
  React.act(async () => {
    for (let i = 0; i < 10; i += 1) await new Promise((resolve) => setImmediate(resolve));
  });
async function pass(ms: number) {
  await React.act(async () => mock.timers.tick(ms));
  await settle();
}
async function send(at: string, event: string, data: unknown, id?: number) {
  const head = id === undefined ? "" : `id: ${id}\n`;
  open
    .get(at)!
    .enqueue(new TextEncoder().encode(`${head}event: ${event}\ndata: ${JSON.stringify(data)}\n\n`));
  await settle();
}
async function show(next: "visible" | "hidden") {
  visibility = next;
  await React.act(async () => void document.dispatchEvent(new win.Event("visibilitychange")));
  await settle();
}

let unmount = async () => {};
let now = 1_000_000;
async function mount(status: string) {
  run = { status, logs: [{ id: 5 }] };
  const root = createRoot(document.createElement("div"));
  unmount = () => React.act(async () => root.unmount());
  await React.act(async () => root.render(React.createElement(OptimizationDetailView)));
  await settle();
}
beforeEach(() => {
  // Each test starts later than the one before, so no GET answer is still cached.
  now += 1_000_000;
  mock.timers.enable({ apis: ["setTimeout", "setInterval", "Date"], now });
  visibility = "visible";
  tab = "logs";
  open.clear();
  sent = [];
  quotaNotices = 0;
});
afterEach(async () => {
  await unmount();
  mock.timers.reset();
});

void it("a hidden run page keeps its streams for 30 s, then sends nothing", async () => {
  await mount("running");
  assert.deepEqual([...open.keys()].sort(), [LOGS, RUN]);
  await show("hidden");
  await pass(29_000);
  assert.equal(open.size, 2);
  await pass(1000);
  sent = [];
  let events = 0;
  for (let logs = 2; logs < 302; logs += 1) {
    await pass(2000);
    if (!open.has(RUN)) continue;
    events += 1;
    await send(RUN, "message", { status: "running", log_count: logs, progress_count: 0 });
  }
  console.log(`10 min hidden: ${sent.length} requests, ${events} run stream events`);
  assert.deepEqual([sent, events, open.size], [[], 0, 0]);
});

void it("a visible run page still reads the usage each 2 s", async () => {
  tab = "usage";
  await mount("running");
  sent = [];
  for (let i = 0; i < 5; i += 1) await pass(2000);
  assert.equal(count("/usage"), 5);
});

void it("on return the log resumes after the last row it got, and the quota toast shows", async () => {
  await mount("running");
  assert.equal(count(`${LOGS}?after_id=5`), 1);
  await send(LOGS, "logs", { entries: [{ id: 6 }, { id: 9 }] }, 9);
  await show("hidden");
  await pass(30_000);
  await show("visible");
  assert.equal(count(LOGS), 2);
  assert.equal(count(`${LOGS}?after_id=9`), 1);
  // The fetch on return can win the race against the stream; the toast must not be lost.
  run.logs = [{ id: 6 }, { id: 9 }, { id: 12, event: "log.quota_full" }];
  await send(RUN, "message", { status: "running", log_count: 4, progress_count: 1 });
  await send(LOGS, "logs", { entries: [{ id: 12, event: "log.quota_full" }] }, 12);
  assert.equal(quotaNotices, 1);
});

void it("a run that ends while the tab is hidden shows its end on return", async () => {
  await mount("running");
  await show("hidden");
  await pass(30_000);
  run.status = "success";
  sent = [];
  await show("visible");
  assert.equal(count(RUN), 1);
  await send(RUN, "message", { status: "success", log_count: 1, progress_count: 0 });
  assert.equal(count("?"), 1, "one read of the run");
  await send(RUN, "done", { status: "success" });
  assert.equal(open.size, 0);
});

void it("a run that is over does not open its stream again on each return", async () => {
  await mount("success");
  await send(RUN, "message", { status: "success", log_count: 0, progress_count: 0 });
  await send(RUN, "done", { status: "success" });
  sent = [];
  for (let i = 0; i < 3; i += 1) {
    await show("hidden");
    await pass(60_000);
    await show("visible");
    await pass(1000);
  }
  assert.deepEqual(sent, []);
});

void it("a paused run closes its stream in a hidden tab and opens it on return", async () => {
  await mount("paused");
  assert.deepEqual([...open.keys()], [RUN]);
  await show("hidden");
  await pass(30_000);
  assert.equal(open.size, 0);
  await show("visible");
  assert.deepEqual([...open.keys()], [RUN]);
});
