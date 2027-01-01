/*
 * Mounts the MCP servers button with its data in jsdom, against a fake backend.
 * mcp-scope.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, beforeEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { ChatSummary } from "@/features/local-engine/types";

// The new texts are not in the catalog before the texts of all features join it.
const texts = { "mcp_scope.busy": "text:busy", "mcp_scope.save_failed": "text:save_failed" };

// A popover's imports reach a stylesheet that Node cannot load.
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.endsWith(".css")) return { shortCircuit: true, url: "data:text/javascript," };
    return nextResolve(specifier, context);
  },
});

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  // The subagent model chip loads provider logos, which read these at import.
  customElements: dom.window.customElements,
  matchMedia: (query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener() {},
    removeListener() {},
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent: () => true,
  }),
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  HTMLButtonElement: dom.window.HTMLButtonElement,
  Element: dom.window.Element,
  SVGElement: dom.window.SVGElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  DocumentFragment: dom.window.DocumentFragment,
  ShadowRoot: dom.window.ShadowRoot,
  MutationObserver: dom.window.MutationObserver,
  localStorage: dom.window.localStorage,
  sessionStorage: dom.window.sessionStorage,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  MouseEvent: dom.window.MouseEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: (cb: FrameRequestCallback) => setTimeout(() => cb(0), 0),
  cancelAnimationFrame: (id: number) => clearTimeout(id),
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  { ...buildActiveCatalog("en"), ...texts };
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = { apiUrl: "http://api.test", appVersion: "0", localMode: true };



let calls: Array<{ path: string; body: Record<string, unknown> }> = [];
let answer = { servers: [{ name: "docs", on: true }, { name: "mail", on: true }], chat: {}, folder: {} };
/** The code of a refusal, by the end of the path. */
let refuse: Record<string, string> = {};
let engine = "ready";
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const { pathname } = new URL(String(input), "http://api.test");
  calls.push({ path: pathname, body: typeof init?.body === "string" ? JSON.parse(init.body) : {} });
  const refused = Object.entries(refuse).find(([end]) => pathname.endsWith(end));
  if (refused) return Response.json({ code: refused[1], reason: "x" }, { status: 409 });
  if (pathname.endsWith("/engine/status")) return Response.json({ state: engine });
  if (pathname.endsWith("/engine/mcp-servers")) return Response.json({ result: answer });
  return Response.json({ result: null });
}) as typeof fetch;
const sent = (end: string) => calls.filter((call) => call.path.endsWith(end)).map((call) => call.body);

const { createRoot } = await import("react-dom/client");
const { toast } = await import("react-toastify");
const { msg } = await import("@/shared/lib/messages");
const { LocaleProvider } = await import("@/shared/providers");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { noteEngineChat } = await import("@/features/local-engine/chats");
const { McpScopeButton, useMcpScope } = await import("../index");
const { resetLayoutHintsForTests } = await import("@/shared/lib/layout-hint");

const toasts: string[] = [];
toast.error = ((content: unknown) => {
  toasts.push(String(content));
  return "";
}) as typeof toast.error;

type Options = Parameters<typeof useMcpScope>[0];
const draftRef: Options["draftRef"] = { current: {} };
function Probe(options: Options) {
  const scope = useMcpScope(options);
  return scope.shown ? <McpScopeButton {...scope} onOpenSettings={() => {}} /> : null;
}

let root: ReturnType<typeof createRoot> | null = null;
beforeEach(() => {
  calls = [];
  refuse = {};
  engine = "ready";
  answer = { servers: [{ name: "docs", on: true }, { name: "mail", on: true }], chat: {}, folder: {} };
  toasts.length = 0;
  draftRef.current = {};
  localStorage.clear();
  resetLayoutHintsForTests();
  noteEngineChat({ id: "main" } as ChatSummary);
});
const unmount = async () => {
  await React.act(async () => root?.unmount());
  root = null;
  document.body.replaceChildren();
};
afterEach(unmount);
after(() => dom.window.close());

const wait = (ms = 60) => React.act(() => new Promise<void>((r) => setTimeout(r, ms)));
const text = () => document.body.textContent ?? "";
async function show(options: Partial<Options> = {}) {
  root ??= createRoot(document.body.appendChild(document.createElement("div")));
  await React.act(async () =>
    root!.render(
      <LocaleProvider initialLocale="en">
        <TooltipProvider>
          <Probe
            chatId="main"
            sessionKey="main"
            account="claudeAgent"
            permissionMode="auto"
            folder="/code/app"
            busy={false}
            draftRef={draftRef}
            {...options}
          />
        </TooltipProvider>
      </LocaleProvider>,
    ),
  );
  await wait();
}
const click = async (element: Element | null | undefined, what: string) => {
  assert.ok(element, `no ${what} in ${text()}`);
  await React.act(async () => (element as HTMLElement).click());
  await wait();
};
const trigger = () => document.querySelector(`button[aria-label^="${msg("mcp_scope.title")}"], button[aria-haspopup]`);
const openMenu = () => click(trigger(), "button");
const toggle = (name: string) => {
  const all = [...document.querySelectorAll('[role="switch"]')];
  const found = all.find((each) => each.closest("li, label, div")?.textContent?.includes(name));
  return found;
};
const pickFolder = () =>
  click(
    [...document.querySelectorAll("button, [role=radio], [role=tab]")].find(
      (each) => each.textContent === msg("mcp_scope.this_folder"),
    ),
    "folder level",
  );

void test("the button lists the user's servers, and a switch is saved for this chat", async () => {
  await show();
  await openMenu();
  assert.match(text(), /docs/);
  assert.match(text(), /mail/);
  assert.deepEqual(sent("/mcp-servers")[0], {
    chatId: "main",
    account: "claudeAgent",
    permissionMode: "auto",
    folder: "/code/app",
  });
  await click(toggle("docs"), "switch");
  assert.deepEqual(sent("/mcpScope/setChat"), [{ args: ["main", { docs: false }] }]);
  assert.equal(toggle("docs")?.getAttribute("aria-checked"), "false");
});

void test("a switch of the folder is saved for the folder", async () => {
  await show();
  await openMenu();
  await pickFolder();
  await click(toggle("mail"), "switch");
  assert.deepEqual(sent("/mcpScope/setFolder"), [{ args: ["/code/app", { mail: false }] }]);
  assert.deepEqual(sent("/mcpScope/setChat"), []);
});

void test("a new chat keeps its switches for the first message", async () => {
  await show({ chatId: null, sessionKey: "new" });
  await openMenu();
  await click(toggle("docs"), "switch");
  assert.deepEqual(draftRef.current, { docs: false });
  assert.deepEqual(sent("/mcpScope/setChat"), []);
  await show({ chatId: null, sessionKey: "newer" });
  assert.deepEqual(draftRef.current, {});
});

void test("a working chat keeps its switches and says why", async () => {
  await show({ busy: true });
  await openMenu();
  await click(toggle("docs"), "switch");
  assert.deepEqual(toasts, ["text:busy"]);
  assert.deepEqual(sent("/mcpScope/setChat"), []);
  assert.equal(toggle("docs")?.getAttribute("aria-checked"), "true");
});

void test("a failed save goes back to what the engine has", async () => {
  refuse = { "/mcpScope/setChat": "refused" };
  await show();
  await openMenu();
  await click(toggle("docs"), "switch");
  assert.deepEqual(toasts, ["text:save_failed"]);
  assert.equal(toggle("docs")?.getAttribute("aria-checked"), "true");
});

void test("a list that does not load can load again", async () => {
  refuse = { "/mcp-servers": "failed" };
  await show();
  await openMenu();
  assert.match(text(), new RegExp(msg("mcp_scope.failed")));
  refuse = {};
  await click(document.querySelector(`[aria-label="${msg("mcp_scope.retry")}"]`), "retry");
  assert.match(text(), /docs/);
});

void test("no button without the engine, without a CLI, or for a CLI that cannot switch servers", async () => {
  await show({ account: null });
  assert.equal(trigger(), null);
  await unmount();
  engine = "off";
  await show();
  assert.equal(trigger(), null);
  await unmount();
  engine = "ready";
  refuse = { "/mcp-servers": "unsupported" };
  await show({ account: "pi" });
  assert.equal(trigger(), null);
});
