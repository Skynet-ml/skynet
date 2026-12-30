/*
 * Mounts the version tab in jsdom and holds its requests. version-waits.render.test.ts
 * runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, beforeEach, mock, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { BlackboxRunResult } from "@/shared/types/api";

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
const matchMedia = (media: string) => ({
  matches: false,
  media,
  addEventListener() {},
  removeEventListener() {},
});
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
  matchMedia,
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.assign(win, { matchMedia, __APP_MESSAGES__: buildActiveCatalog("en") });
Object.defineProperty(globalThis, "navigator", { configurable: true, value: win.navigator });
win.HTMLElement.prototype.scrollIntoView = () => {};
registerHooks({
  load: (url, context, next) =>
    url.endsWith(".css")
      ? { format: "module", source: "", shortCircuit: true }
      : next(url, context),
});
after(() => win.close());

const { createRoot } = await import("react-dom/client");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { BestVersionTab } = await import("./BestVersionTab");
const { expectedWait } = await import("@/shared/lib/wait-estimate");

let held: Array<{ path: string; answer: (response: Response) => void }> = [];
globalThis.fetch = ((input: RequestInfo | URL) =>
  new Promise<Response>((answer) =>
    held.push({ path: new URL(String(input), "https://example.test").pathname, answer }),
  )) as typeof fetch;

let clock = 0;
const settle = () =>
  React.act(async () => {
    for (let i = 0; i < 20; i += 1) await new Promise((resolve) => setImmediate(resolve));
  });
const pass = async (ms: number) => {
  clock += ms;
  await React.act(async () => mock.timers.tick(ms));
};
/** Fail every request that waits on a path with this part. */
const fail = async (part: string) => {
  const [now, later] = [true, false].map((hit) =>
    held.filter((r) => r.path.includes(part) === hit),
  );
  assert.ok(now!.length > 0, `a request for ${part}: ${held.map((r) => r.path).join()}`);
  held = later!;
  for (const { answer } of now!) answer(Response.json({ detail: "Down" }, { status: 400 }));
  await settle();
};

const PATCH = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n";
let container: HTMLElement;
let unmount = async () => {};
beforeEach(async () => {
  mock.timers.enable({ apis: ["setInterval"] });
  mock.method(performance, "now", () => clock);
  held = [];
  container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  unmount = () => React.act(async () => root.unmount());
  const result = {
    optimizer_name: "gepa",
    strategy_mode: "single",
    engine_used: "gepa",
    seed_candidate: "",
    best_candidate: PATCH,
    details: {},
  } as unknown as BlackboxRunResult;
  await React.act(async () =>
    root.render(
      <TooltipProvider>
        <BestVersionTab result={result} repository optimizationId="run-1" />
      </TooltipProvider>,
    ),
  );
  await settle();
});
afterEach(async () => {
  await unmount();
  container.remove();
  mock.timers.reset();
  mock.restoreAll();
});
const bars = () =>
  [...container.querySelectorAll("[role=progressbar]")].map((b) => b.getAttribute("aria-label"));

void test("the open file and the file list each show their own long wait", async () => {
  assert.deepEqual(bars(), []);
  const said = [...container.querySelectorAll("[role=status]")].map((s) => s.textContent).join();
  assert.match(said, /Loading the file…/);
  assert.match(said, /Reading the repository…/);
  await pass(6000);
  assert.deepEqual(bars().sort(), ["Loading the file…", "Reading the repository…"]);
  await fail("tree");
  assert.deepEqual(bars(), ["Loading the file…"], "a list that failed waits no more");
  await fail("file");
  assert.deepEqual(bars(), []);
});

void test("a long download shows its progress until it ends", async () => {
  await fail("tree");
  await fail("file");
  const button = [...container.querySelectorAll("button")].find((b) =>
    /download/i.test(b.getAttribute("aria-label") ?? ""),
  )!;
  await React.act(async () => button.click());
  await settle();
  await pass(6000);
  const label = button.getAttribute("aria-label");
  assert.deepEqual(bars(), [label]);
  await React.act(async () =>
    button.dispatchEvent(new win.KeyboardEvent("keydown", { key: "ArrowLeft", bubbles: true })),
  );
  assert.notEqual(button.getAttribute("aria-label"), label, "another version is on screen");
  assert.ok(bars().includes(label), "the line still names the version that downloads");
  await fail("archive");
  // The other version read its own files.
  await fail("tree");
  assert.deepEqual(bars(), []);
  assert.equal(button.disabled, false);
});

void test("the file list learns its time apart from the repository tree of a new run", async () => {
  await pass(6000);
  const list = held.find((r) => r.path.includes("tree"))!;
  held = held.filter((r) => r !== list);
  list.answer(Response.json({ entries: [], truncated: false }));
  await settle();
  assert.equal(expectedWait("run-repo-tree"), 6000);
  assert.equal(expectedWait("repo-tree"), null);
  await fail("file");
  assert.equal(expectedWait("repo-file"), null);
});
