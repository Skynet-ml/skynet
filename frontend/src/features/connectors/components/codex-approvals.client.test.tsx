/*
 * node --test cannot load .tsx, so run this file through jiti. From frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { ToolApproval } from "@/features/local-engine/types";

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
  "connectors.codex_approvals.title": "Always allowed",
  "connectors.codex_approvals.revoke": "Revoke",
  "connectors.codex_approvals.revoke_tool": "Revoke {tool}",
  "connectors.codex_approvals.revoke_all": "Revoke all",
  "connectors.codex_approvals.revoke_failed": "Not revoked",
  "connectors.codex_approvals.failed": "Not loaded",
  "connectors.codex_approvals.folder_gone": "Removed folder",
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
const { CodexApprovals } = await import("./CodexApprovals");

after(() => dom.window.close());
let unmount: (() => void) | null = null;
afterEach(() => {
  unmount?.();
  unmount = null;
  document.body.innerHTML = "";
  dom.window.localStorage.clear();
  calls = [];
  toasts = [];
  state = "ready";
  delete testWindow.__APP_ENV__;
});

const settle = () => new Promise((done) => setTimeout(done, 20));
async function mount({ local = true } = {}) {
  if (local) testWindow.__APP_ENV__ = { localMode: true };
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => root.render(<CodexApprovals />));
  await React.act(settle);
  unmount = () => React.act(() => root.unmount());
  return container;
}
const press = async (name: string) => {
  const button = [...document.querySelectorAll("button")].find(
    (node) => (node.getAttribute("aria-label") ?? node.textContent) === name,
  );
  assert.ok(button, name);
  await React.act(async () => button.click());
  await React.act(settle);
};

const approval = (tool: string, over: Partial<ToolApproval> = {}): ToolApproval => ({
  project: "p1",
  account: "codex",
  server: "t3-code",
  tool,
  folder: "/code/shop",
  accountName: "Work",
  ...over,
});
const idOf = ({ project, account, server, tool }: ToolApproval) => ({ project, account, server, tool });

void test("the user takes back one tool, then every other tool", async () => {
  let held = [approval("read"), approval("write"), approval("run", { folder: "", accountName: null })];
  answer = (method, args) => {
    if (method === "mcp/revokeApprovals") {
      const gone = JSON.stringify(args[0]);
      held = held.filter((one) => !gone.includes(JSON.stringify(idOf(one))));
    }
    return { body: { result: held } };
  };
  const view = await mount();
  assert.match(view.textContent!, /shop · Work/);
  assert.match(view.textContent!, /Removed folder/);
  await press("Revoke write");
  assert.deepEqual(calls.at(-1), {
    method: "mcp/revokeApprovals",
    args: [[idOf(approval("write"))]],
  });
  await press("Revoke all");
  assert.deepEqual(calls.at(-1)?.args, [[idOf(approval("read")), idOf(approval("run"))]]);
  assert.deepEqual(held, []);
  assert.equal(view.textContent, "");
});

void test("a tool that Codex keeps stays in the list with a message", async () => {
  answer = (method) =>
    method === "mcp/approvals" ? { body: { result: [approval("read")] } } : { status: 500, body: {} };
  const view = await mount();
  await press("Revoke read");
  assert.deepEqual(toasts, ["Not revoked"]);
  assert.match(view.textContent!, /read/);
});

void test("a failed list says so, and the retry loads it", async () => {
  answer = () => ({ status: 500, body: {} });
  const view = await mount();
  assert.match(view.textContent!, /Not loaded/);
  answer = () => ({ body: { result: [approval("read")] } });
  await press(view.querySelector("button")!.getAttribute("aria-label")!);
  assert.match(view.textContent!, /Always allowed/);
  assert.match(view.textContent!, /read/);
});

void test("nothing shows without an allowed tool, and the web app asks nothing", async () => {
  answer = () => ({ body: { result: [] } });
  assert.equal((await mount()).textContent, "");
  unmount?.();
  calls = [];
  delete testWindow.__APP_ENV__;
  assert.equal((await mount({ local: false })).textContent, "");
  assert.deepEqual(calls, []);
});
