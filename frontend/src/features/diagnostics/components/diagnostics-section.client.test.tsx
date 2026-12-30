/*
 * node --test cannot load .tsx, so run this file through jiti. From frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { DiagnosticsReport } from "@/features/local-engine/types";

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
type TestWindow = { __APP_MESSAGES__: unknown; __APP_ENV__?: { localMode?: true } };
const testWindow = dom.window as unknown as TestWindow;
testWindow.__APP_MESSAGES__ = {
  ...buildActiveCatalog("en"),
  "diagnostics.stop_failed": "The process did not stop",
  "diagnostics.open_folder_failed": "The folder did not open",
  "diagnostics.errors_unread": "The error list could not be read",
  "diagnostics.logs_unread": "The logs could not be read",
};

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

let toasts: string[] = [];
const { toast } = await import("react-toastify");
toast.error = ((content: unknown) => {
  toasts.push(String(content));
  return "";
}) as typeof toast.error;

const { createRoot } = await import("react-dom/client");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { DiagnosticsSection } = await import("./DiagnosticsSection");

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
        <DiagnosticsSection />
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

const STARTED = "2026-12-01T09:08:07.000Z";
const minutesAgo = (minutes: number) => new Date(Date.now() - minutes * 60_000).toISOString();
const report = (over: Partial<DiagnosticsReport> = {}): DiagnosticsReport => ({
  checkedAt: new Date().toISOString(),
  service: { version: "1.2.3", system: "macOS", pid: 100, startedAt: STARTED },
  processes: [
    {
      pid: 100,
      startedAt: STARTED,
      name: "Skynet",
      command: "/bin/node",
      cpu: 1,
      memoryBytes: 1000,
      canStop: false,
    },
    {
      pid: 200,
      startedAt: STARTED,
      name: "claude",
      command: "/bin/claude",
      cpu: 2,
      memoryBytes: 2000,
      canStop: true,
    },
  ],
  samples: [
    { at: minutesAgo(30), cpu: 1, memoryBytes: 1000 },
    { at: minutesAgo(0), cpu: 3, memoryBytes: 3000 },
  ],
  errors: [],
  logs: [],
  ...over,
});

void test("nothing shows and nothing is asked in the web app", async () => {
  answer = () => ({ body: { result: report() } });
  const page = await mount({ local: false });
  assert.equal(page.textContent, "");
  assert.deepEqual(calls, []);
});

void test("nothing shows while the engine is off, or when this computer has no list", async () => {
  answer = () => ({ body: { result: report() } });
  state = "off";
  assert.equal((await mount()).textContent, "");
  assert.deepEqual(calls, []);
  unmount?.();
  state = "ready";
  answer = () => ({ status: 422, body: { code: "unsupported", message: "raw" } });
  assert.equal((await mount()).textContent, "");
});

void test("the processes show, and only the owned one can stop", async () => {
  answer = (method) => ({ body: { result: method === "diagnostics/read" ? report() : null } });
  const page = await mount();
  assert.match(page.textContent ?? "", /1\.2\.3/);
  assert.match(page.textContent ?? "", /claude/);
  assert.equal(document.querySelectorAll('[aria-label="Stop Skynet"]').length, 0);
  const headers = [...page.querySelectorAll("th")];
  const header = (label: string) => headers.find((item) => item.textContent?.trim() === label);
  assert.ok(header("Name")?.querySelector("button"), "a value column sorts");
  assert.equal(header("Stop")?.querySelector("button svg"), null, "the stop column has no arrow");

  await click("Stop claude");
  assert.equal(calls.filter(({ method }) => method === "diagnostics/stopProcess").length, 0);
  await click("Stop process");
  assert.deepEqual(
    calls.filter(({ method }) => method === "diagnostics/stopProcess"),
    [{ method: "diagnostics/stopProcess", args: [200, STARTED] }],
  );
  assert.equal(calls.at(-1)?.method, "diagnostics/read", "the list is read again");
});

void test("the export has the values, without the stop column and the commands", async () => {
  answer = () => ({ body: { result: report() } });
  await mount();
  let file: Blob | null = null;
  const { createObjectURL, revokeObjectURL } = URL;
  URL.createObjectURL = (blob) => {
    file = blob as Blob;
    return "blob:test";
  };
  URL.revokeObjectURL = () => {};
  try {
    await click("Export table");
    await React.act(async () => {
      [...document.querySelectorAll("button")]
        .find((item) => item.textContent?.startsWith("JSON"))
        ?.click();
      await settle();
    });
  } finally {
    Object.assign(URL, { createObjectURL, revokeObjectURL });
  }
  const rows = JSON.parse(await file!.text()) as Array<Record<string, unknown>>;
  assert.deepEqual(Object.keys(rows[0]!).sort(), ["cpu", "memoryBytes", "name", "pid"]);
  assert.equal(rows.length, 2);
});

void test("a refused stop shows a message without the raw reason", async () => {
  toasts = [];
  answer = (method) =>
    method === "diagnostics/read"
      ? { body: { result: report() } }
      : { status: 409, body: { code: "refused", message: "raw" } };
  await mount();
  await click("Stop claude");
  await click("Stop process");
  assert.deepEqual(toasts, ["The process did not stop"]);
});

void test("a failure can be tried again, and unreadable errors are not called zero", async () => {
  answer = () => ({ status: 503, body: { code: "disconnected", message: "raw" } });
  const page = await mount();
  assert.doesNotMatch(page.textContent ?? "", /raw/);
  answer = () => ({ body: { result: report({ errors: null, logs: null }) } });
  await click("Try again");
  assert.match(page.textContent ?? "", /The error list could not be read/);
  assert.match(page.textContent ?? "", /The logs could not be read/);
  assert.deepEqual(calls.at(-1)?.args, [true], "a try by hand does not take the kept answer");
});

void test("nothing is measured after the tab closes", async () => {
  answer = () => ({ body: { result: report() } });
  await mount();
  unmount?.();
  unmount = null;
  const before = calls.length;
  await new Promise((done) => setTimeout(done, 5_300));
  assert.equal(calls.length, before);
});
