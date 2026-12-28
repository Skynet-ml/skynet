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

let shell: Record<string, unknown> = {};
const useWizard = () => shell;
stub("../../hooks/use-unified-wizard", {
  useWizardV2: useWizard,
  useWizardV2Shell: useWizard,
  useWizardV2ShellOptional: useWizard,
});
const { SetupDraftBar } = await jiti.import<{
  SetupDraftBar: React.ComponentType<{ startWait: unknown }>;
}>("./UnifiedWizard");
const { OptimizerPicker } = await jiti.import<{
  OptimizerPicker: React.ComponentType<{ mode: string }>;
}>("./OptimizerPicker");
const { TooltipProvider } = await jiti.import<{
  TooltipProvider: React.ComponentType<React.PropsWithChildren>;
}>("@/shared/ui/primitives/tooltip");
const { expectedWait } = await jiti.import<{
  expectedWait: (key: string) => number | null;
}>("@/shared/lib/wait-estimate");
const { createRoot } = await import("react-dom/client");

let clock = 0;
const pass = async (ms: number) => {
  clock += ms;
  await React.act(async () => mock.timers.tick(ms));
};
let container: HTMLElement;
let show = async (_node: React.ReactElement) => {};
let unmount = async () => {};
beforeEach(() => {
  mock.timers.enable({ apis: ["setInterval"] });
  mock.method(performance, "now", () => clock);
  win.localStorage.clear();
  container = document.createElement("div");
  const root = createRoot(container);
  show = (node) =>
    React.act(async () => root.render(React.createElement(TooltipProvider, null, node)));
  unmount = () => React.act(async () => root.unmount());
});
afterEach(async () => {
  await unmount();
  mock.timers.reset();
  mock.restoreAll();
});
const status = () => container.querySelector('[role="status"]')?.textContent ?? "";
const text = () => container.textContent ?? "";

const draft = (over: Record<string, unknown>) => ({
  lock: null,
  agentWriting: false,
  conflict: false,
  syncing: false,
  saveFailed: false,
  ...over,
});
const bar = (startWait: unknown = null) => React.createElement(SetupDraftBar, { startWait });

void it("the setup line shows the time of a draft load outside its status, and learns a good one", async () => {
  // The draft that never came gives no lock.
  for (const [lock, learned] of [
    [null, null],
    ["mine", 3000],
  ] as const) {
    shell = { submitPhase: "idle", draft: draft({ syncing: true }) };
    await show(bar());
    const quiet = text();
    await pass(3000);
    assert.notEqual(text(), quiet, "a long load shows its time");
    assert.equal(status(), quiet, "the status keeps its text");
    shell = { submitPhase: "idle", draft: draft({ lock }) };
    await show(bar());
    assert.equal(expectedWait("submit-draft"), learned, `lock ${lock}`);
  }
});

void it("the setup line shows the time of a run's start outside its status", async () => {
  shell = { submitPhase: "sending", draft: draft({}) };
  await show(bar());
  const quiet = text();
  assert.equal(status(), quiet);
  await show(bar({ elapsedMs: 3000, fraction: 0.4, secondsLeft: 4, late: false }));
  assert.notEqual(text(), quiet);
  assert.equal(status(), quiet);
});

void it("the optimizer check shows its wait, and only a check with a catalog teaches its time", async () => {
  const picker = () => React.createElement(OptimizerPicker, { mode: "none" });
  const wizard = (loading: boolean, optimizerCatalog: unknown) => ({
    state: { optimizer: { choice: "auto" } },
    patchOptimizer() {},
    optimizerCatalog,
    optimizerCatalogLoading: loading,
    runSource: "hosted",
    guided: false,
  });
  const catalog = { data_mode: "none", sandbox_available: true, options: [] };
  for (const [answer, learned] of [
    [null, null],
    [catalog, 3000],
  ] as const) {
    shell = wizard(true, null);
    await show(picker());
    assert.ok(!container.querySelector('[role="progressbar"]'), "a short check shows no line");
    await pass(3000);
    const line = container.querySelector('[role="progressbar"]');
    assert.ok(line, "a long check shows its line");
    assert.equal(line.closest('[role="status"]'), null);
    shell = wizard(false, answer);
    await show(picker());
    assert.ok(!container.querySelector('[role="progressbar"]'));
    assert.equal(expectedWait("optimizer-catalog"), learned);
  }
});
