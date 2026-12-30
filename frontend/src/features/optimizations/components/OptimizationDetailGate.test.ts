import assert from "node:assert/strict";
import { Module, registerHooks } from "node:module";
import path from "node:path";
import { after, afterEach, beforeEach, it, mock } from "node:test";
import * as React from "react";
import { createJiti } from "jiti";
import { JSDOM } from "jsdom";

// The page pulls in a skeleton stylesheet that Node cannot load.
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
Object.assign(win, { matchMedia });
Object.defineProperty(globalThis, "navigator", { configurable: true, value: win.navigator });
after(() => win.close());

const jiti = createJiti(import.meta.url, {
  jsx: true,
  alias: { "@/": `${path.join(process.cwd(), "src")}/` },
});
const { buildActiveCatalog } = await jiti.import<{
  buildActiveCatalog: (locale: string) => Record<string, string>;
}>("@/shared/lib/messages.server");
Object.assign(win, { __APP_MESSAGES__: buildActiveCatalog("en") });
function stub(id: string, exports: Record<string, unknown>) {
  const resolved = jiti.resolve(id);
  const module = new Module(resolved);
  module.exports = exports;
  module.loaded = true;
  jiti.cache[resolved] = module;
}
// Another id in each test: the client keeps a read for some seconds.
let id = "run-1";
// One object, as in Next: the page probes again when the router changes.
const router = { push: () => {}, replace: () => {} };
let tab = "overview";
stub("next/navigation", {
  useParams: () => ({ id }),
  usePathname: () => `/optimizations/${id}`,
  useRouter: () => router,
  useSearchParams: () => new URLSearchParams({ tab }),
});
stub("next-auth/react", { useSession: () => ({ data: null, status: "authenticated" }) });
stub("./OverviewTab", {
  OverviewTab: ({ payloadWait }: { payloadWait: unknown }) =>
    React.createElement("p", null, `the OverviewTab${payloadWait ? " waits" : ""}`),
});
for (const name of [
  "BestVersionTab",
  "CodeTab",
  "ConfigTab",
  "ContinuousTab",
  "LogsTab",
  "RunCostChip",
  "ShareDialog",
]) {
  stub(`./${name}`, { [name]: () => React.createElement("p", null, `the ${name}`) });
}
const { OptimizationDetailGate } = await jiti.import<{
  OptimizationDetailGate: React.ComponentType;
}>("./OptimizationDetailGate");
const { layoutHint, resetLayoutHintsForTests } = await jiti.import<{
  layoutHint: (key: string) => number[] | null;
  resetLayoutHintsForTests: () => void;
}>("@/shared/lib/layout-hint");
/** The times that this kind of wait taught so far, in this test. */
const learned = (key: string) => layoutHint(`wait:${key}`) ?? [];
const { createRoot } = await import("react-dom/client");

/** Requests for a run by path after its id, and the answers that wait. */
let sent: string[] = [];
let held: Array<() => void> = [];
let hold = (_at: string) => false;
/** The caller cannot read the run, but the public corpus has it. */
let isPublic = false;
globalThis.fetch = (async (input: RequestInfo | URL) => {
  const { pathname } = new URL(String(input), "https://example.test");
  const [, run, at] = /\/(run-\d+)(.*)$/.exec(pathname) ?? [];
  if (run === undefined) return Response.json({}, { status: 404 });
  sent.push(`${run}${at}`);
  if (hold(at!)) await new Promise<void>((resolve) => held.push(resolve));
  if (at !== (isPublic ? "/public" : "")) return Response.json({}, { status: 404 });
  const job = {
    optimization_id: run,
    optimization_type: "blackbox",
    name: `Name of ${run}`,
    status: "success",
    logs: [],
    progress_events: [],
    latest_metrics: {},
  };
  return Response.json(
    isPublic
      ? { optimization_id: run, role: "viewer", owner: null, status: job, payload: {} }
      : job,
  );
}) as typeof fetch;

const settle = () =>
  React.act(async () => {
    for (let i = 0; i < 10; i += 1) await new Promise((resolve) => setImmediate(resolve));
  });
const release = async () => {
  for (const answer of held.splice(0)) answer();
  await settle();
};
let clock = 0;
const pass = async (ms: number) => {
  clock += ms;
  await React.act(async () => mock.timers.tick(ms));
};

let container: HTMLElement;
let show = async () => {};
let unmount = async () => {};
beforeEach(() => {
  mock.timers.enable({ apis: ["setInterval"] });
  mock.method(performance, "now", () => clock);
  win.localStorage.clear();
  resetLayoutHintsForTests();
  sent = [];
  held = [];
  hold = () => false;
  id = "run-1";
  tab = "overview";
  isPublic = false;
  container = document.createElement("div");
  const root = createRoot(container);
  show = async () => {
    await React.act(async () => root.render(React.createElement(OptimizationDetailGate)));
    await settle();
  };
  unmount = () => React.act(async () => root.unmount());
});
afterEach(async () => {
  await unmount();
  mock.timers.reset();
  mock.restoreAll();
});
const text = () => container.textContent ?? "";

void it("reads the run once and shows a long wait's progress over the bones", async () => {
  hold = (at) => at === "";
  await show();
  assert.ok(container.querySelector("[role=status]"), "the bones speak");
  assert.ok(!container.querySelector("[role=progressbar]"), "a short wait shows no progress");
  await pass(6000);
  assert.ok(container.querySelector("[role=progressbar]"));
  await release();
  assert.match(text(), /Name of run-1/);
  assert.ok(!container.querySelector("[role=progressbar]"));
  assert.equal(sent.filter((request) => request === "run-1").length, 1);
});

void it("never shows the last run under the address of another", async () => {
  await show();
  hold = (at) => at === "";
  id = "run-2";
  await show();
  assert.doesNotMatch(text(), /Name of run-1/);
  await release();
  assert.match(text(), /Name of run-2/);
});

void it("another run starts the wait again, and only its own time is learned", async () => {
  const before = learned("run-page");
  id = "run-3";
  hold = (at) => at === "";
  await show();
  await pass(20_000);
  id = "run-4";
  await show();
  await pass(500);
  assert.ok(!container.querySelector("[role=progressbar]"), "the clock starts again");
  await pass(5500);
  assert.ok(container.querySelector("[role=progressbar]"));
  await release();
  assert.match(text(), /Name of run-4/);
  assert.deepEqual(learned("run-page"), [...before, 6000]);
});

void it("a run that only the public corpus has teaches no time and leaves with its address", async () => {
  const before = learned("run-page");
  id = "run-5";
  isPublic = true;
  hold = (at) => at === "";
  await show();
  await pass(6000);
  await release();
  assert.match(text(), /Name of run-5/);
  assert.deepEqual(learned("run-page"), before);
  id = "run-6";
  await show();
  assert.doesNotMatch(text(), /Name of run-5/);
  await release();
});

void it("the Overview gets the wait for the payload", async () => {
  id = "run-7";
  hold = (at) => at.startsWith("/payload");
  await show();
  assert.match(text(), /the OverviewTab$/);
  await pass(6000);
  assert.match(text(), /the OverviewTab waits/);
  await release();
  assert.doesNotMatch(text(), /waits/);
  assert.deepEqual(learned("run-payload"), [], "a payload that did not load teaches nothing");
});

void it("the config tab shows bones, not an empty config, until its payload comes", async () => {
  tab = "config";
  id = "run-8";
  hold = (at) => at.startsWith("/payload");
  await show();
  assert.doesNotMatch(text(), /the ConfigTab/);
  await pass(6000);
  assert.ok(container.querySelector("[role=progressbar]"));
  await release();
  assert.match(text(), /the ConfigTab/);
});

void it("a return to a run before the next one loads reads it again", async () => {
  id = "run-9";
  await show();
  hold = (at) => at === "";
  id = "run-10";
  await show();
  id = "run-9";
  await show();
  await release();
  // The bones may know the name too, so look for the page itself.
  assert.match(text(), /the OverviewTab/);
});
