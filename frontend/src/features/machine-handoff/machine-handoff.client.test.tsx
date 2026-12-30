/*
 * Mounts the move of a chat in jsdom: menu item, dialog and status, with a fake backend.
 * machine-handoff.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { Module } from "node:module";
import { after, afterEach, beforeEach, test } from "node:test";
import { fileURLToPath } from "node:url";
import * as React from "react";
import { createJiti } from "jiti";
import { JSDOM } from "jsdom";
import type { HandoffOptions } from "@/features/local-engine/types";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type * as Radix from "radix-ui";
import type * as Chats from "@/features/local-engine/chats";
import type * as Handoff from "./index";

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
  HTMLInputElement: dom.window.HTMLInputElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  MouseEvent: dom.window.MouseEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");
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

const opened: string[] = [];
const toasts: string[] = [];
stub("react", React as unknown as Record<string, unknown>);
// The package has another file for `import` than for `require`.
stub(
  "react-toastify",
  { toast: { error: (message: string) => toasts.push(message) } },
  fileURLToPath(import.meta.resolve("react-toastify")),
);
stub("@/features/settings", { useSettingsActions: () => ({ openTo: (tab: string) => opened.push(tab) }) });

/** Skynet's backend: `answers` has the reply of each engine method, and `lines` feeds the open watches. */
const calls: Array<{ method: string; args: unknown }> = [];
let answers: Record<string, () => unknown> = {};
let engineState = "ready";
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

const { Popover } = await jiti.import<typeof Radix>("radix-ui");
const { noteEngineChat } = await jiti.import<typeof Chats>("@/features/local-engine/chats");
const { ChatHandoff, ChatHandoffItem, MoveChatHost } = await jiti.import<typeof Handoff>("./index.ts");

const CHAT = "chat-1";
const options: HandoffOptions = {
  computers: [
    { environmentId: "env-a", projectId: "p-1", name: "Studio", block: null },
    { environmentId: "env-b", projectId: null, name: "Laptop", block: "no_repository" },
  ],
  messages: 3,
  code: { branch: "fix/login", commitsNotPushed: 2, filesNotCommitted: 1 },
  waits: false,
};
const app = (chat = CHAT) => (
  <>
    <Popover.Root defaultOpen>
      <Popover.Content>
        <ChatHandoffItem chat={chat} />
      </Popover.Content>
    </Popover.Root>
    <MoveChatHost />
    <ChatHandoff chatId={chat}>
      <textarea aria-label="message box" />
    </ChatHandoff>
  </>
);
const show = async (chat?: string) => {
  await act(async () => view.render(app(chat)));
  await settle();
};
const box = () => document.querySelector('[aria-label="message box"]');

beforeEach(() => {
  calls.length = 0;
  toasts.length = 0;
  answers = { "handoff/linked": () => true };
  engineState = "ready";
  lines.clear();
  opened.length = 0;
  localStorage.clear();
  noteEngineChat({ id: CHAT } as Parameters<typeof noteEngineChat>[0]);
  view = createRoot(host);
});
afterEach(() => act(async () => view.unmount()));
after(() => dom.window.close());

test("the menu item opens the dialog, and Move starts the move to the picked computer", async () => {
  answers["handoff/options"] = () => options;
  await show();
  await press("Move to another computer");
  assert.deepEqual(called("handoff/options"), [[CHAT]]);
  for (const part of ["Studio", "Laptop", "The repository is not on that computer.", "fix/login", "2 commits not pushed", "1 file not committed", "3 messages"]) {
    assert.ok(text().includes(part), `"${part}" is not in: ${text()}`);
  }
  await press("Move to Studio");
  assert.deepEqual(called("handoff/start"), [[CHAT, "env-a", "p-1"]]);
});

test("a chat that is not in the engine has no menu item and no watch", async () => {
  await show("hosted-chat");
  assert.equal(button("Move to another computer"), undefined);
  assert.equal(lines.size, 0);
  assert.deepEqual(calls, []);
  assert.ok(box());
});

test("the menu item is hidden without a linked computer, and when the engine does not say", async () => {
  answers["handoff/linked"] = () => false;
  await show();
  assert.deepEqual(called("handoff/linked"), [[]]);
  assert.equal(button("Move to another computer"), undefined);
  await act(async () => view.unmount());
  view = createRoot(host);
  answers["handoff/linked"] = () => json({ code: "internal", message: "raw engine text" }, 500);
  await show();
  assert.equal(button("Move to another computer"), undefined);
  assert.ok(!text().includes("raw engine text"));
  assert.deepEqual(toasts, []);
});

test("a chat that moves or moved shows its status although no computer is linked now", async () => {
  answers["handoff/linked"] = () => false;
  await show();
  assert.equal(button("Move to another computer"), undefined);
  await send("handoff/watch", { phase: "moving", computer: "Studio", startedAt: Date.now() });
  assert.ok(text().includes("Moving to Studio"));
  assert.equal(box(), null);
  await send("handoff/watch", { phase: "moved", computer: "Studio" });
  assert.ok(text().includes("This chat continues on Studio"));
  assert.equal(box(), null);
});

test("the last computer went away after the menu opened: the dialog leads to the settings of linked computers", async () => {
  answers["handoff/options"] = () => ({ ...options, computers: [] });
  await show();
  await press("Move to another computer");
  assert.ok(text().includes("Link another computer first"));
  await press("Open Settings");
  assert.deepEqual(opened, ["security"]);
  assert.deepEqual(called("handoff/start"), []);
});

test("options that do not load can be read again", async () => {
  answers["handoff/options"] = () => json({ code: "internal", message: "raw engine text" }, 500);
  await show();
  await press("Move to another computer");
  assert.ok(text().includes("Could not load your computers"));
  assert.ok(!text().includes("raw engine text"));
  answers["handoff/options"] = () => options;
  await press("Try again");
  assert.ok(text().includes("Studio"));
});

test("unknown Git facts are not shown as pushed", async () => {
  answers["handoff/options"] = () => ({ ...options, code: { branch: null, commitsNotPushed: null, filesNotCommitted: 0 } });
  await show();
  await press("Move to another computer");
  assert.ok(text().includes("3 messages"));
  assert.ok(!text().includes("All committed and pushed"));
});

test("the message box hides only while the chat moves and after it moved", async () => {
  await show();
  assert.ok(box());
  await send("handoff/watch", { phase: "waiting", computer: "Studio" });
  assert.ok(text().includes("Moves to Studio after this answer"));
  assert.ok(box());
  await press("Keep it here");
  assert.deepEqual(called("handoff/cancel"), [[CHAT]]);
  await send("handoff/watch", { phase: "moving", computer: "Studio", startedAt: new Date().toISOString() });
  assert.ok(text().includes("Moving to Studio"));
  assert.equal(box(), null);
  await send("handoff/watch", { phase: "moved", computer: "Studio" });
  assert.ok(text().includes("This chat continues on Studio"));
  assert.equal(button("Open there"), undefined);
  assert.equal(box(), null);
});

test("a failed move gives the message box back, says why, and can run again", async () => {
  await show();
  await send("handoff/watch", { phase: "failed", computer: "Studio", reason: "conflicts" });
  assert.ok(text().includes("The code has merge conflicts. Resolve them first. The chat and its files are still here."));
  assert.ok(box());
  await press("Try again");
  assert.deepEqual(called("handoff/retry"), [[CHAT]]);
  answers["handoff/cancel"] = () => json({ code: "internal", message: "raw engine text" }, 500);
  await press("Continue here");
  assert.deepEqual(toasts, ["That did not work. The chat did not change. Try again."]);
});
