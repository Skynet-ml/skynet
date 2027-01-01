/*
 * node --test cannot load .tsx, so run this file through jiti. From frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { WrappedReport } from "../types";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  Window: dom.window.Window,
  HTMLElement: dom.window.HTMLElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  HTMLTextAreaElement: dom.window.HTMLTextAreaElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Text: dom.window.Text,
  NodeFilter: dom.window.NodeFilter,
  DocumentFragment: dom.window.DocumentFragment,
  customElements: dom.window.customElements,
  HTMLStyleElement: dom.window.HTMLStyleElement,
  ShadowRoot: dom.window.ShadowRoot,
  SVGElement: dom.window.SVGElement,
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  FocusEvent: dom.window.FocusEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  localStorage: dom.window.localStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
  IntersectionObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
dom.window.matchMedia = (query: string) => ({
  matches: false,
  media: query,
  onchange: null,
  addListener() {},
  removeListener() {},
  addEventListener() {},
  removeEventListener() {},
  dispatchEvent: () => true,
});
// The provider-logo styles read these from the global scope when they load.
Object.assign(globalThis, {
  matchMedia: dom.window.matchMedia,
  customElements: dom.window.customElements,
  HTMLStyleElement: dom.window.HTMLStyleElement,
  ShadowRoot: dom.window.ShadowRoot,
  SVGElement: dom.window.SVGElement,
});
dom.window.HTMLElement.prototype.scrollIntoView = () => {};
// JSDOM has no animations. The story moves on when one ends, and these never end.
dom.window.HTMLElement.prototype.animate = () =>
  ({ cancel() {}, pause() {}, play() {} }) as unknown as Animation;
type TestWindow = { __APP_MESSAGES__: unknown; __APP_ENV__?: { localMode?: true } };
const testWindow = dom.window as unknown as TestWindow;
testWindow.__APP_MESSAGES__ = buildActiveCatalog("en");

/** What the chat engine answers. A test replaces it. */
let state = "ready";
let answer: (method: string, args: unknown[]) => { status?: number; body: unknown };
let calls: Array<{ method: string; args: unknown[] }> = [];
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const { pathname } = new URL(String(input), "https://api.example.test");
  const reply = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), {
      status,
      headers: { "Content-Type": "application/json" },
    });
  if (pathname === "/local/engine/status") return reply({ state, message: "" });
  const method = pathname.replace("/local/engine/v1/", "");
  const { args } = JSON.parse(String(init?.body)) as { args: unknown[] };
  calls.push({ method, args });
  const { body, status } = answer(method, args);
  return reply(body, status);
}) as typeof fetch;

const { createRoot } = await import("react-dom/client");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { WrappedSection } = await import("./WrappedSection");

after(() => dom.window.close());
let unmount: (() => void) | null = null;
afterEach(() => {
  unmount?.();
  unmount = null;
  document.body.innerHTML = "";
  dom.window.localStorage.clear();
  calls = [];
  state = "ready";
  delete testWindow.__APP_ENV__;
});

const settle = () => new Promise((done) => setTimeout(done, 20));
async function mount({ local = true } = {}) {
  if (local) testWindow.__APP_ENV__ = { localMode: true };
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => {
    root.render(
      <TooltipProvider>
        <WrappedSection />
      </TooltipProvider>,
    );
  });
  await React.act(settle);
  unmount = () => React.act(() => root.unmount());
  return container;
}
const button = (name: string) => {
  const found = [...document.querySelectorAll<HTMLElement>("button")].find(
    (item) => item.getAttribute("aria-label") === name || item.textContent?.trim() === name,
  );
  assert.ok(found, `no button ${name}`);
  return found;
};
const click = (name: string) =>
  React.act(async () => {
    button(name).click();
    await settle();
  });

const report = (over: Partial<WrappedReport> = {}): WrappedReport => ({
  year: 2026,
  prompts: 321,
  chatsDone: 12,
  daily: [{ day: "2026-03-02", prompts: 321 }],
  peakAgents: 2,
  title: "regular",
  ...over,
});

void test("nothing shows and nothing is asked in the web app or with the engine off", async () => {
  answer = () => ({ body: { result: report() } });
  assert.equal((await mount({ local: false })).textContent, "");
  unmount?.();
  state = "off";
  assert.equal((await mount()).textContent, "");
  assert.deepEqual(calls, []);
});

void test("the year opens with the numbers of the engine", async () => {
  answer = () => ({ body: { result: report() } });
  const page = await mount();
  assert.deepEqual(calls, [
    { method: "wrapped/read", args: [Intl.DateTimeFormat().resolvedOptions().timeZone] },
    { method: "providers/list", args: [] },
  ]);
  assert.match(page.textContent ?? "", /Your 2026 in Skynet/);
  await click("Open");
  assert.match(document.body.textContent ?? "", /In 2026 you sent 321 prompts/);
});

void test("a short year says how many prompts are missing, and has no story", async () => {
  answer = () => ({ body: { result: report({ prompts: 3 }) } });
  const page = await mount();
  assert.match(page.textContent ?? "", /So far: 3\./);
  assert.equal(page.querySelector("button"), null);
});

void test("a failure can be tried again", async () => {
  answer = () => ({ status: 503, body: { code: "disconnected", message: "raw" } });
  const page = await mount();
  assert.match(page.textContent ?? "", /Your year did not load/);
  assert.doesNotMatch(page.textContent ?? "", /raw/);
  answer = () => ({ body: { result: report() } });
  await click("Try again");
  assert.match(page.textContent ?? "", /Your year of chats/);
});

void test("the families, the other tools and the new models each have a slide", async () => {
  answer = () => ({
    body: {
      result: report({
        families: [
          { start: "2026-03-01", shares: { claude: 0.8, codex: 0.2 } },
          { start: "2026-04-01", shares: { claude: 0.3, codex: 0.7 } },
        ],
        spend: { since: "2026-03-02", totalUsd: 40, models: [], restUsd: 40 },
        allTools: { totalUsd: 100, ownUsd: 40, complete: true },
        launches: [
          { model: "Model A", hours: 3 },
          { model: "Model B", hours: 72 },
        ],
      }),
    },
  });
  await mount();
  await click("Open");
  const text = () => document.body.textContent ?? "";
  await click("Next");
  assert.match(text(), /Claude or Codex\?You switched once\./);
  assert.match(document.querySelector("figure table")?.textContent ?? "", /80%20%/);
  await click("Next");
  await click("Next");
  assert.match(text(), /All your tools came to \$100\.40% of it was in Skynet\./);
  await click("Next");
  assert.match(text(), /You tried Model A after 3 hours\./);
  assert.match(text(), /3 days/);
});

void test("the use of Cursor is off until the user turns it on, and the year then loads again", async () => {
  let usageAllowed = false;
  let signIn = "signed_out";
  answer = (method, args) => {
    if (method === "providers/setUsageAccess") usageAllowed = args[1] === "allowed";
    return method === "providers/list"
      ? { body: { result: [{ account: "cursor", signIn, cursor: { usageAllowed } }] } }
      : { body: { result: report() } };
  };
  await mount();
  const toggle = () => document.querySelector<HTMLElement>('[role="switch"]');
  assert.equal(toggle(), null);
  unmount?.();
  signIn = "signed_in";
  const page = await mount();
  assert.equal(toggle()!.getAttribute("aria-checked"), "false");
  assert.match(page.textContent ?? "", /sends the key of the account to Cursor/);
  calls = [];
  await click("Include your use of Cursor");
  assert.deepEqual(calls.map(({ method }) => method), ["providers/setUsageAccess", "providers/list", "wrapped/read"]);
  assert.deepEqual(calls[0]!.args, ["cursor", "allowed"]);
  assert.equal(toggle()!.getAttribute("aria-checked"), "true");
});

void test("a slide compares the spend of the computers", async () => {
  answer = () => ({
    body: {
      result: report({
        spend: { since: "2026-03-02", totalUsd: 40, models: [], restUsd: 40 },
        byComputer: [{ name: "Office", usd: 30 }, { name: "Laptop", usd: 10 }],
      }),
    },
  });
  await mount();
  await click("Open");
  await click("Next");
  await click("Next");
  const text = document.body.textContent ?? "";
  assert.match(text, /Office had the most use\./);
  assert.match(text, /\$30/);
  assert.match(text, /Laptop.*\$10/);
});

void test("the row says which computers the year counts, and the spend slide tells the last 30 days", async () => {
  answer = () => ({
    body: {
      result: report({
        computers: { read: 2, missing: ["Attic", "Office"] },
        spend: { since: "2026-03-02", totalUsd: 40, models: [], restUsd: 40, recentUsd: 7 },
      }),
    },
  });
  const page = await mount();
  assert.match(page.textContent ?? "", /It counts 2 computers\.Not counted: Attic and Office\./);
  await click("Open");
  await click("Next");
  assert.match(document.body.textContent ?? "", /In the last 30 days of the summary: \$7\./);
});

void test("a year of one computer says nothing about computers or an empty month", async () => {
  answer = () => ({
    body: { result: report({ spend: { since: "2026-03-02", totalUsd: 40, models: [], restUsd: 40 } }) },
  });
  const page = await mount();
  assert.doesNotMatch(page.textContent ?? "", /computers|Not counted/);
  await click("Open");
  await click("Next");
  assert.doesNotMatch(document.body.textContent ?? "", /last 30 days/);
});

void test("the places among other people say with whom the year is compared", async () => {
  answer = () => ({
    body: {
      result: report({
        title: "night_shift",
        compared: { from: "2026-11-22", to: "2026-12-21" },
        startedBeforePercent: 75,
        rankings: [
          { stat: "night", value: 0.4, typical: 0.03, topPercent: 0.4 },
          { stat: "busiest_day", value: 210, typical: 31.5, topPercent: 6 },
        ],
      }),
    },
  });
  await mount();
  await click("Open");
  const text = () => document.body.textContent ?? "";
  const source = /people who used T3 Code in 2026, for November 22 to December 21\..*sends nothing/;
  assert.match(text(), /You started before 75% of people\./);
  assert.match(text(), source);
  await click("Next");
  assert.match(text(), /You sent 210 prompts in one day\.That is more than 94% of people\./);
  assert.match(text(), /You210Typical32/);
  assert.match(text(), source);
  await click("Next");
  assert.doesNotMatch(text(), /Compared with/);
  await click("Next");
  assert.match(text(), /40% of your prompts come after midnight\. That is more than 99\.6% of people\./);
  assert.match(text(), source);
});
