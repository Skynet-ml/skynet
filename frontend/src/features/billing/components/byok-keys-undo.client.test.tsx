/* byok-keys-section.render.test.ts runs this file through jiti. */
import assert from "node:assert/strict";
import { after, afterEach, beforeEach, mock, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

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
  HTMLIFrameElement: dom.window.HTMLIFrameElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Text: dom.window.Text,
  Event: dom.window.Event,
  KeyboardEvent: dom.window.KeyboardEvent,
  MouseEvent: dom.window.MouseEvent,
  FocusEvent: dom.window.FocusEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  NodeFilter: dom.window.NodeFilter,
  DocumentFragment: dom.window.DocumentFragment,
  customElements: dom.window.customElements,
  localStorage: dom.window.localStorage,
  sessionStorage: dom.window.sessionStorage,
  location: dom.window.location,
  history: dom.window.history,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
  // A Node BroadcastChannel with a listener keeps the process alive after the tests.
  BroadcastChannel: undefined,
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
dom.window.matchMedia = ((query: string) => ({
  matches: false,
  media: query,
  addEventListener() {},
  removeEventListener() {},
  addListener() {},
  removeListener() {},
  onchange: null,
  dispatchEvent: () => false,
})) as never;
Object.assign(globalThis, { matchMedia: dom.window.matchMedia });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");
const appEnv = { apiUrl: "https://api.example.test", localMode: true };
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = appEnv;

interface Key {
  id: string;
  last4: string;
  provider?: string;
  api_base?: string;
}
let keys: Key[] = [];
let refuse = false;
let sent: string[] = [];
let saves = 0;
let saveStatus = 422;
const list = () => ({
  keys: keys.map((key, i) => ({
    provider: "openai",
    ...key,
    label: null,
    status: "verified",
    added_at: "2026-01-01T00:00:00Z",
    sort_order: i,
  })),
  openrouter_oauth_available: false,
});
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const { pathname } = new URL(String(input));
  if (init?.method === "DELETE") {
    const id = pathname.split("/").at(-1)!;
    sent.push(id);
    if (refuse) return Response.json({ detail: "down" }, { status: 500 });
    keys = keys.filter((key) => key.id !== id);
    return Response.json(list());
  }
  if (init?.method === "PUT" || init?.method === "POST") {
    saves += 1;
    return Response.json({ detail: "down" }, { status: saveStatus });
  }
  if (pathname.endsWith("/billing/byok/keys")) return Response.json(list());
  return Response.json({}, { status: 404 });
}) as typeof fetch;

const { createRoot } = await import("react-dom/client");
const { SessionProvider } = await import("next-auth/react");
const { ToastContainer, toast } = await import("react-toastify");
const { cancelHeldDeletes } = await import("@/shared/ui/undo-delete");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { ByokKeysProvider, useByokKeys } = await import("../providers/byok-provider");
const { ByokKeysSection } = await import("./ByokKeysSection");

let store: ReturnType<typeof useByokKeys>;
function Probe() {
  store = useByokKeys();
  return null;
}
const settle = () =>
  React.act(async () => {
    for (let i = 0; i < 5; i += 1) await new Promise((resolve) => setTimeout(resolve, 5));
  });
const cards = () => [...document.querySelectorAll("li[data-key-id]")];
const shown = () => cards().map((card) => card.getAttribute("data-key-id"));
const message = () => document.querySelector<HTMLElement>('.Toastify__toast[data-in="true"]');
const press = async (el: Element) => {
  await React.act(async () => {
    el.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true, detail: 1 }));
  });
  await settle();
};
const removeCard = (index: number) =>
  press(
    [...cards()[index]!.querySelectorAll("button")].find((b) =>
      b.getAttribute("aria-label")?.startsWith("Remove"),
    )!,
  );
const timeEnds = async () => {
  await React.act(async () => {
    for (let i = 0; i < 40; i += 1) mock.timers.tick(200);
  });
  await settle();
};

let root: ReturnType<typeof createRoot>;
let start = Date.now();
beforeEach(async () => {
  mock.timers.enable({ apis: ["setInterval", "Date"], now: (start += 3_600_000) });
  keys = [
    { id: "k-1", last4: "1111" },
    { id: "k-2", last4: "2222" },
    { id: "k-3", last4: "3333" },
  ];
  refuse = false;
  sent = [];
  const host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  const session = { user: { name: "test" }, expires: "2099-01-01T00:00:00Z" };
  await React.act(async () =>
    root.render(
      <SessionProvider session={session as never} refetchOnWindowFocus={false}>
        <ByokKeysProvider>
          <Probe />
          <TooltipProvider>
            <ByokKeysSection />
          </TooltipProvider>
        </ByokKeysProvider>
        <ToastContainer />
      </SessionProvider>,
    ),
  );
  await settle();
});
afterEach(async () => {
  await React.act(async () => {
    cancelHeldDeletes();
    toast.dismiss();
  });
  await React.act(async () => root.unmount());
  document.body.replaceChildren();
  mock.timers.reset();
});
after(() => dom.window.close());

void test("a removed key goes from the list, and still works until the message closes", async () => {
  await removeCard(1);
  assert.deepEqual(shown(), ["k-1", "k-3"]);
  assert.match(
    message()!.textContent!,
    /2222.* will be removed\. It works until this message closes\./,
  );
  // The rest of the app still has the key, and a new read does not bring the card back.
  await React.act(async () => store.reload());
  assert.equal(store.keys.length, 3);
  assert.deepEqual(shown(), ["k-1", "k-3"]);
  assert.deepEqual(sent, []);
  await timeEnds();
  assert.deepEqual(sent, ["k-2"]);
  assert.equal(store.keys.length, 2);
});

void test("Undo puts the key back in its place", async () => {
  await removeCard(1);
  await press(message()!.querySelector("button")!);
  assert.deepEqual(shown(), ["k-1", "k-2", "k-3"]);
  assert.deepEqual(sent, []);
});

void test("a refused delete puts the key back in its place with an error", async () => {
  refuse = true;
  await removeCard(1);
  await timeEnds();
  assert.deepEqual(sent, ["k-2"]);
  assert.deepEqual(shown(), ["k-1", "k-2", "k-3"]);
  assert.equal(message()?.classList.contains("Toastify__toast--error"), true);
});

void test("a new secret under the id of the removed key stays", async () => {
  await removeCard(1);
  keys = keys.map((key) => (key.id === "k-2" ? { ...key, last4: "9999" } : key));
  await timeEnds();
  assert.deepEqual(sent, []);
  assert.deepEqual(shown(), ["k-1", "k-2", "k-3"]);
});

/** Import one key from JSON; the save fails. */
async function importKey(secret: string) {
  const find = (text: string) =>
    [...document.querySelectorAll("button")].find((b) => b.textContent?.includes(text))!;
  await press(find("JSON"));
  const area = document.querySelector("textarea")!;
  const set = Object.getOwnPropertyDescriptor(
    dom.window.HTMLTextAreaElement.prototype,
    "value",
  )!.set!;
  await React.act(async () => {
    set.call(area, JSON.stringify([{ provider: "openai", api_key: secret }]));
    area.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
  saves = 0;
  await press(document.querySelector('[aria-label="Validate"]')!);
  await press(find("Import"));
  assert.equal(saves, 1);
}
void test("an import that fails leaves the delete of the key as it was", async () => {
  saveStatus = 422;
  await removeCard(0);
  await importKey("sk-new-9999");
  assert.deepEqual(shown(), ["k-2", "k-3"]);
  await timeEnds();
  assert.deepEqual(sent, ["k-1"]);
});

void test("the row of a custom server stays with the focus when its only key goes", async () => {
  appEnv.localMode = false;
  try {
    keys = [{ id: "c-1", last4: "", provider: "custom", api_base: "http://127.0.0.1:8080/v1" }];
    await React.act(async () => store.reload());
    await settle();
    await removeCard(0);
    assert.deepEqual(shown(), []);
    // With no key, the address names it.
    assert.match(message()!.textContent!, /The key http:\/\/127\.0\.0\.1:8080\/v1 will be removed/);
    assert.match(document.body.textContent!, /Custom/);
    assert.notEqual(document.activeElement, document.body);
    await timeEnds();
    assert.deepEqual(sent, ["c-1"]);
    assert.equal(store.keys.length, 0);
    assert.notEqual(document.activeElement, document.body);
  } finally {
    appEnv.localMode = true;
  }
});
