/*
 * The 5-minute session check gives a new token while a dataset is open. The
 * unsaved cells stay, and the save uses the new token.
 * dataset-editor-token.render.test.ts runs this file through jiti.
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, beforeEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/chat",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  customElements: dom.window.customElements,
  HTMLElement: dom.window.HTMLElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  MutationObserver: dom.window.MutationObserver,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  MouseEvent: dom.window.MouseEvent,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  localStorage: dom.window.localStorage,
  CSS: { escape: (value: string) => value },
  // An open channel would keep the test process alive.
  BroadcastChannel: undefined,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
dom.window.HTMLElement.prototype.scrollIntoView = () => {};
dom.window.matchMedia = (() => ({
  matches: false,
  addEventListener() {},
  removeEventListener() {},
})) as never;
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

// CSS has no behavior in this DOM test; the real view still mounts.
registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});
const { createRoot } = await import("react-dom/client");
const { __NEXTAUTH } = await import("next-auth/react");
const { SessionProvider } = await import("@/shared/providers/session-provider");
const { LocaleProvider } = await import("@/shared/providers/locale-provider");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { DatasetEditorView } = await import("./DatasetEditorView");

const sessionWith = (token: string) => ({
  user: { email: "user@example.test", name: "User" },
  expires: "2099-01-01T00:00:00.000Z",
  backendAccessToken: token,
});

let token = "";
let rowsFail = false;
let holdRows: Promise<void> | null = null;
let loads: string[] = [];
let saves: Array<{ url: string; auth: string | null; cell: unknown }> = [];
globalThis.fetch = async (input, init) => {
  const url = String(input);
  if (url.includes("/api/auth/session")) return Response.json(sessionWith(token));
  const dataset = /\/datasets\/library\/([^/]+)\/rows$/.exec(url)?.[1];
  if (dataset && init?.method === "PUT") {
    const body = JSON.parse(String(init.body)) as { rows: Array<{ q: unknown }> };
    const auth = new Headers(init.headers).get("Authorization");
    saves.push({ url: dataset, auth, cell: body.rows[0]?.q });
    return Response.json({ id: dataset });
  }
  if (dataset) {
    loads.push(dataset);
    await holdRows;
    if (rowsFail) return Response.json({ detail: "no" }, { status: 403 });
    return Response.json({
      columns: ["q"],
      rows: [{ q: `saved ${dataset}` }],
      column_schema: null,
    });
  }
  if (url.includes("/optimizations")) return Response.json({ optimizations: [] });
  return Response.json({ datasets: [] });
};

const wait = (ms: number) =>
  React.act(async () => void (await new Promise((resolve) => setTimeout(resolve, ms))));

let show = async (_id: string) => {};
let close = () => {};
beforeEach(() => {
  token = "old";
  rowsFail = false;
  holdRows = null;
  loads = [];
  saves = [];
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const session = sessionWith("old");
  show = async (id) => {
    await React.act(async () =>
      root.render(
        <SessionProvider session={session as never}>
          <LocaleProvider initialLocale="en">
            <TooltipProvider>
              <DatasetEditorView datasetId={id} onBack={() => {}} />
            </TooltipProvider>
          </LocaleProvider>
        </SessionProvider>,
      ),
    );
    await wait(20);
  };
  close = () => {
    React.act(() => root.unmount());
    container.remove();
  };
});
afterEach(() => close());
after(() => dom.window.close());

const cell = () => document.querySelector<HTMLInputElement>('[data-cell="0:q"]');

/** Double-click the cell and type, as a user does. */
async function type(text: string) {
  await React.act(async () => {
    cell()!.dispatchEvent(new MouseEvent("dblclick", { bubbles: true }));
  });
  await React.act(async () => {
    const setValue = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
    setValue.call(cell(), text);
    cell()!.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

/** Run the 5-minute session check of NextAuth; it returns this token. */
async function rotate(next: string) {
  token = next;
  __NEXTAUTH._lastSync = 0;
  await React.act(async () => void (await __NEXTAUTH._getSession({ event: "poll" })));
  await wait(20);
}

void test("a new token keeps the unsaved cell, and the save uses the new token", async () => {
  await show("a");
  assert.equal(cell()?.value, "saved a");
  await type("typed");
  await rotate("new");
  assert.equal(cell()?.value, "typed");
  await wait(900);
  assert.deepEqual(saves, [{ url: "a", auth: "Bearer new", cell: "typed" }]);
  assert.deepEqual(loads, ["a"]);
});

void test("another dataset still loads after a new token", async () => {
  await show("a");
  await rotate("new");
  await show("b");
  assert.equal(cell()?.value, "saved b");
  await show("a");
  assert.equal(cell()?.value, "saved a");
});

void test("a new token during the first load still opens the dataset", async () => {
  let release = () => {};
  holdRows = new Promise((resolve) => (release = resolve));
  await show("a");
  assert.equal(cell(), null);
  await rotate("new");
  release();
  await wait(20);
  assert.equal(cell()?.value, "saved a");
});

void test("a new token loads a dataset that failed to load, also after a good one", async () => {
  await show("a");
  rowsFail = true;
  await show("b");
  assert.equal(cell(), null);
  rowsFail = false;
  await rotate("new");
  assert.equal(cell()?.value, "saved b");
  rowsFail = true;
  await show("c");
  rowsFail = false;
  await show("b");
  assert.equal(cell()?.value, "saved b");
});
