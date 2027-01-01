/*
 * Mounts the guest link of a chat in jsdom, with a fake backend. No service exists here.
 * guest-link.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { Module } from "node:module";
import { after, afterEach, beforeEach, test } from "node:test";
import { fileURLToPath } from "node:url";
import * as React from "react";
import { createJiti } from "jiti";
import { JSDOM } from "jsdom";
import type { ChatSummary, GuestLink, GuestLinkState } from "@/features/local-engine/types";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type * as Broadcast from "@/shared/lib/device-prefs";
import type * as Chats from "@/features/local-engine/chats";
import type * as Panel from "./GuestLinkPanel";
import type * as Strip from "./GuestStrip";
import { READ_ONLY_ENV } from "@/shared/lib/__fixtures__/paired-fetch";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "http://127.0.0.1/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  localStorage: dom.window.localStorage,
  HTMLElement: dom.window.HTMLElement,
  DocumentFragment: dom.window.DocumentFragment,
  HTMLInputElement: dom.window.HTMLInputElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  MouseEvent: dom.window.MouseEvent,
  customElements: dom.window.customElements,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
  matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ = buildActiveCatalog("en");
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = { apiUrl: "http://127.0.0.1", appVersion: "", localMode: true };

const root = `${process.cwd()}/src/`;
const jiti = createJiti(import.meta.url, {
  jsx: { runtime: "classic" },
  alias: { "@/": root },
  moduleCache: true,
});
function stub(id: string, exports: Record<string, unknown>, resolved = jiti.resolve(id)) {
  const module = new Module(resolved);
  module.exports = exports;
  module.loaded = true;
  jiti.cache[resolved] = module as (typeof jiti.cache)[string];
}

const toasts: string[] = [];
stub("react", React as unknown as Record<string, unknown>);
// The package has another file for `import` than for `require`.
stub(
  "react-toastify",
  {
    cssTransition: () => null,
    toast: Object.fromEntries(
      ["error", "info", "success"].map((kind) => [kind, (message: string) => toasts.push(message)]),
    ),
  },
  fileURLToPath(import.meta.resolve("react-toastify")),
);

/** Skynet's backend: `answers` has the reply of each engine method, and `lines` feeds the open watches. */
const calls: Array<{ method: string; args: unknown }> = [];
let answers: Record<string, () => unknown> = {};
const engineState = "ready";
const lines = new Map<string, ReadableStreamDefaultController<Uint8Array>>();
const json = (body: unknown, status = 200) => Response.json(body, { status });
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input)).pathname.split("/local/engine/")[1] ?? "";
  if (path === "status") return json({ state: engineState, message: null });
  const method = path.replace("v1/", "");
  const body = init?.body ? JSON.parse(String(init.body)) : null;
  if (method.endsWith("/watch")) {
    if (answers[method]) return answers[method]() as Response;
    return new Response(new ReadableStream<Uint8Array>({ start: (controller) => void lines.set(method, controller) }));
  }
  calls.push({ method, args: body?.args ?? body });
  const answer = answers[method]?.() ?? null;
  return answer instanceof Response ? answer : json({ result: answer, chatId: body?.chatId });
}) as typeof fetch;

const { act } = React;
const { createRoot } = await import("react-dom/client");
const host = document.body.appendChild(document.createElement("div"));
let view: ReturnType<typeof createRoot>;
const settle = () => act(async () => void (await new Promise((done) => setTimeout(done, 30))));
const send = async (method: string, value: unknown) => {
  await act(async () => lines.get(method)!.enqueue(new TextEncoder().encode(`${JSON.stringify({ type: "value", value })}\n`)));
  await settle();
};
const text = () => document.body.textContent ?? "";
const button = (name: string) =>
  [...document.querySelectorAll("button")].find((each) => (each.getAttribute("aria-label") ?? each.textContent?.trim()) === name);
const press = async (name: string) => {
  const found = button(name);
  assert.ok(found, `no button "${name}" in: ${text()}`);
  await act(async () => found.click());
  await settle();
};
const called = (method: string) => calls.filter((call) => call.method === method).map((call) => call.args);

const { setDevicePrefs } = await jiti.import<typeof Broadcast>("@/shared/lib/device-prefs");
const { noteEngineChat } = await jiti.import<typeof Chats>("@/features/local-engine/chats");
const { GuestStrip } = await jiti.import<typeof Strip>("./GuestStrip.tsx");
const { GuestLinkPanel } = await jiti.import<typeof Panel>("./GuestLinkPanel.tsx");

const LINK: GuestLink = { id: "share-1", guestName: "Sam", expiresAt: "2099-01-01T00:00:00.000Z", waiting: [] };
const MESSAGE = { id: "m-1", text: "Try the other parser", submittedAt: "2026-12-30T08:00:00.000Z", files: [] };
const ADDRESS = "https://computer.example.test/guest#secret";
const push = (link: GuestLink | null, enabled = true) =>
  send("guestLinks/watch", { enabled, link } satisfies GuestLinkState);
const refused = (reason: string) => () => json({ code: "refused", message: "raw engine text", reason }, 409);

beforeEach(() => {
  calls.length = 0;
  toasts.length = 0;
  answers = {};
  lines.clear();
  localStorage.clear();
  view = createRoot(host);
  noteEngineChat({ id: "chat-1", status: "idle" } as unknown as ChatSummary);
});
afterEach(async () => {
  await act(async () => setDevicePrefs({ coverPrivate: false }));
  await act(async () => view.unmount());
});
after(() => dom.window.close());

const confirmStop = async () => {
  const confirm = [...document.querySelectorAll<HTMLButtonElement>('[role="dialog"] button, [role="alertdialog"] button')].find(
    (each) => each.textContent?.trim() === "Stop sharing",
  );
  await act(async () => confirm!.click());
  await settle();
};

const show = async (node: React.ReactNode) => {
  await act(async () => view.render(node));
  await settle();
};

void test("a chat that the engine does not have opens no guest watch", async () => {
  await show(<GuestStrip chatId="web-chat" />);
  assert.equal(text(), "");
  assert.equal(lines.has("guestLinks/watch"), false);
});

void test("the strip shows only with a link, and names who follows", async () => {
  await show(<GuestStrip chatId="chat-1" />);
  await push(null);
  assert.equal(text(), "");
  await push({ ...LINK, guestName: null });
  assert.ok(text().includes("Nobody opened the link yet"));
  await push(LINK);
  assert.ok(text().includes("Sam follows this chat"));
  await push({ ...LINK, expiresAt: "2020-01-01T00:00:00.000Z" });
  assert.ok(text().includes("The link expired"));
});

void test("a proposed message goes to the agent or away only by the user", async () => {
  await show(<GuestStrip chatId="chat-1" />);
  await push({ ...LINK, waiting: [MESSAGE] });
  assert.ok(text().includes("Sam proposes a message") && text().includes("Try the other parser"));
  assert.deepEqual(calls.filter(({ method }) => method.startsWith("guestLinks/")), []);
  await press("Send to the agent");
  assert.deepEqual(called("guestLinks/send"), [["chat-1", "m-1"]]);
  await press("Dismiss");
  assert.deepEqual(called("guestLinks/dismiss"), [["chat-1", "m-1"]]);
});

void test("a send that fails keeps the message and says so without the engine's text", async () => {
  await show(<GuestStrip chatId="chat-1" />);
  await push({ ...LINK, waiting: [MESSAGE] });
  answers["guestLinks/send"] = refused("other");
  await press("Send to the agent");
  assert.deepEqual(toasts, ["The change did not work. Try again."]);
  assert.ok(text().includes("Try the other parser"));
});

void test("stop asks first", async () => {
  await show(<GuestStrip chatId="chat-1" />);
  await push(LINK);
  await press("Stop sharing");
  assert.deepEqual(called("guestLinks/close"), []);
  assert.ok(text().includes("The guest loses access to this chat now."));
  await confirmStop();
  assert.deepEqual(called("guestLinks/close"), [["chat-1", "share-1"]]);
});

void test("the panel tells both ways, and offers no link while guest links are off", async () => {
  await show(<GuestLinkPanel chatId="chat-1" />);
  await push(null, false);
  assert.ok(text().includes("Live link for one guest") && text().includes("Shared copy"));
  assert.ok(text().includes("Guest links are off."));
  assert.equal(button("Create a guest link"), undefined);
});

void test("a new link shows its address once, and not on a shared screen", async () => {
  await show(<GuestLinkPanel chatId="chat-1" />);
  await push(null);
  answers["guestLinks/create"] = () => ({ url: ADDRESS });
  await press("Create a guest link");
  await push({ ...LINK, guestName: null });
  assert.deepEqual(called("guestLinks/create"), [["chat-1"]]);
  assert.ok(text().includes(ADDRESS) && text().includes("ends after 24 hours"));
  await act(async () => setDevicePrefs({ coverPrivate: true }));
  assert.ok(!document.body.innerHTML.includes(ADDRESS));
  await act(async () => setDevicePrefs({ coverPrivate: false }));
  await press("Stop sharing");
  await confirmStop();
  await push(LINK);
  assert.ok(!text().includes(ADDRESS));
});

void test("without a public address the reason shows", async () => {
  await show(<GuestLinkPanel chatId="chat-1" />);
  await push(null);
  answers["guestLinks/create"] = refused("connect_unavailable");
  await press("Create a guest link");
  assert.deepEqual(toasts, ["This needs the public address of T3 Connect. Turn it on in Settings."]);
});

void test("a new link waits until the messages of the guest are done", async () => {
  await show(<GuestLinkPanel chatId="chat-1" />);
  await push({ ...LINK, waiting: [MESSAGE] });
  assert.equal(button("Create a new link")?.disabled, true);
  assert.ok(text().includes("Send or dismiss them first."));
});

void test("a watch that fails offers another try", async () => {
  answers["guestLinks/watch"] = () => json({ code: "unsupported", message: "raw engine text" }, 422);
  await show(<GuestLinkPanel chatId="chat-1" />);
  assert.ok(text().includes("The guest links did not load."));
  delete answers["guestLinks/watch"];
  await press("Try again");
  await push(null);
  assert.ok(button("Create a guest link"));
});

void test("a link that only reads shows the guest's message and answers nothing", async () => {
  const page = dom.window as unknown as { __APP_ENV__?: unknown };
  const before = page.__APP_ENV__;
  page.__APP_ENV__ = READ_ONLY_ENV;
  try {
    await show(<GuestStrip chatId="chat-1" />);
    await push({ ...LINK, waiting: [MESSAGE] });
    for (const name of ["Send to the agent", "Dismiss", "Stop sharing"]) assert.equal(button(name)?.disabled, true, name);
    await show(<GuestLinkPanel chatId="chat-1" />);
    await push(null);
    assert.equal(button("Create a guest link")?.disabled, true);
  } finally {
    page.__APP_ENV__ = before;
  }
});
