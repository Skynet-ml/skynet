// jiti runs this file: node --test cannot load .tsx (see chat-family-rows.render.test.ts).
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, it } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { act } from "react";

import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { AgentToolCall } from "@/shared/ui/agent/types";

import type { ChatFamily, ChatSummary, FamilyMember } from "@/features/local-engine/types";

import type { TabContext } from "./registry";

// A shared module reaches a stylesheet, which Node cannot load.
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.endsWith(".css")) return { shortCircuit: true, url: "data:text/javascript," };
    return nextResolve(specifier, context);
  },
});

const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "https://example.test/" });
dom.window.setInterval = ((f: () => void, ms?: number) =>
  globalThis.setInterval(f, ms)) as unknown as typeof dom.window.setInterval;
dom.window.clearInterval = ((id: number) =>
  globalThis.clearInterval(id)) as unknown as typeof dom.window.clearInterval;
const matchMedia = (query: string) => ({
  matches: false,
  media: query,
  onchange: null,
  addListener() {},
  removeListener() {},
  addEventListener() {},
  removeEventListener() {},
  dispatchEvent: () => true,
});
dom.window.matchMedia = matchMedia as never;
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ = buildActiveCatalog("en");
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = {
  apiUrl: "https://api.example.test",
  localMode: true,
};
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  CustomEvent: dom.window.CustomEvent,
  Event: dom.window.Event,
  KeyboardEvent: dom.window.KeyboardEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  NodeFilter: dom.window.NodeFilter,
  Node: dom.window.Node,
  Element: dom.window.Element,
  customElements: dom.window.customElements,
  self: dom.window,
  MouseEvent: dom.window.MouseEvent,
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
  IS_REACT_ACT_ENVIRONMENT: true,
  requestAnimationFrame: (f: () => void) => setTimeout(f, 0),
  cancelAnimationFrame: (id: number) => clearTimeout(id),
  matchMedia,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });

const PARENT = "chat-1";
const member = (chatId: string, over: Partial<FamilyMember>): FamilyMember => ({
  chatId,
  relation: "delegated",
  title: chatId,
  sideChat: false,
  status: "running",
  model: null,
  createdAt: "2026-12-30T08:00:00.000Z",
  startedAt: "2026-12-30T08:00:00.000Z",
  completedAt: null,
  subagentId: null,
  cardId: null,
  canStop: false,
  wakesParent: null,
  archived: false,
  exists: true,
  ...over,
});
const agent = member("agent-1", { title: "Check the docs", subagentId: "sub-1", cardId: "card-1", canStop: true });
let family: ChatFamily | null = null;
const calls: Array<{ path: string; args: unknown[] }> = [];
let mergeRefused = false;
let mergeGate: Promise<void> | null = null;
let work: unknown = [];
const json = (value: unknown, status = 200) =>
  new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const { pathname } = new URL(String(input));
  if (pathname === "/local/engine/status") return json({ state: "on" });
  if (pathname.endsWith("/threads/nativeWork")) {
    calls.push({ path: pathname, ...(JSON.parse(String(init?.body)) as { args: unknown[] }) });
    return work === null ? json({ detail: { code: "failed", message: "raw words" } }, 500) : json({ result: work });
  }
  if (pathname.endsWith("/threads/family") || pathname.endsWith("/turns/stopSubagent") || pathname.endsWith("/threads/mergeBack")) {
    const { args } = JSON.parse(String(init?.body)) as { args: unknown[] };
    calls.push({ path: pathname, args });
    if (pathname.endsWith("/mergeBack")) await mergeGate;
    if (pathname.endsWith("/mergeBack"))
      return mergeRefused ? json({ code: "refused", reason: "raw words" }, 409) : json({ result: null });
    if (pathname.endsWith("/stopSubagent")) {
      family = { ...family!, members: family!.members.map((m) => ({ ...m, status: "stopped", canStop: false })) };
      return json({ result: null });
    }
    return family
      ? json({ result: family })
      : json({ detail: { code: "failed", message: "raw words" } }, 500);
  }
  return json({ items: [] });
}) as typeof fetch;

const { createRoot } = await import("react-dom/client");
const { AppRouterContext } = await import("next/dist/shared/lib/app-router-context.shared-runtime");
await import("@/shared/ui/agent/message-markdown");
const { noteEngineChat } = await import("@/features/local-engine/chats");
const { formatMsg, msg } = await import("@/shared/lib/messages");
const { toast } = await import("react-toastify");
const toasts: string[] = [];
for (const kind of ["error", "success"] as const)
  toast[kind] = ((content: unknown) => {
    toasts.push(String(content));
    return "";
  }) as typeof toast.error;
const tab = await import("./subagents-tab");

noteEngineChat({ id: PARENT, title: "Main", status: "idle", sideChat: false, parentId: null } as unknown as ChatSummary);

const opened: string[] = [];
const router = { push: (href: string) => opened.push(href) } as never;
const roots: Array<() => Promise<void>> = [];
after(() => dom.window.close());
afterEach(async () => {
  while (roots.length) await roots.pop()!();
  tab.publishSubagents(null);
  calls.length = 0;
  opened.length = 0;
});

async function show(chatKey: string, ref: string | null = null): Promise<HTMLElement> {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  const ctx = {
    chatKey,
    conversationId: chatKey,
    background: { runs: [], refresh() {} },
  } as unknown as TabContext;
  const { Body } = tab.subagentsTab;
  await act(async () =>
    root.render(
      <AppRouterContext.Provider value={router}>
        <Body ctx={ctx} tab={{ id: "t", kind: "subagents", ref } as never} active />
      </AppRouterContext.Provider>,
    ),
  );
  roots.push(async () => {
    await act(async () => root.unmount());
    host.remove();
  });
  return host;
}
async function until(check: () => boolean, what: string): Promise<void> {
  for (let i = 0; i < 100 && !check(); i++)
    await act(async () => new Promise((resolve) => setTimeout(resolve, 10)));
  assert.ok(check(), what);
}
const row = (host: HTMLElement, id: string) => host.querySelector(`[data-subagent="${id}"]`);

void it("shows an agent once, opens its chat and stops it", async () => {
  family = { mergeBackInto: null, members: [agent] };
  const card = {
    id: "card-1",
    tool: "subagent",
    reason: "",
    status: "running",
    startedAt: Date.now(),
    payload: { arguments: {} },
  } as unknown as AgentToolCall;
  tab.publishSubagents({
    items: [{ call: card, children: [] }],
    shells: [],
    canStop: () => true,
    stop: () => {},
    stopAll: () => {},
    formatElapsed: String,
  } as never);
  const host = await show(PARENT);
  await until(() => row(host, "agent-1") !== null, "the agent shows");
  assert.equal(host.querySelectorAll("[data-subagent]").length, 1);
  assert.equal(row(host, "agent-1")!.querySelector("[data-name]")!.textContent, "Check the docs");

  await act(async () => host.querySelector<HTMLElement>('[data-opens="agent-1"]')!.click());
  assert.deepEqual(opened, ["/chat?chat=agent-1"]);

  const stop = formatMsg("agent.background.stop_named", { title: "Check the docs" });
  await act(async () => host.querySelector<HTMLElement>(`[aria-label="${stop}"]`)!.click());
  await until(() => row(host, "agent-1")?.querySelector('[data-status="stopped"]') != null, "it stopped");
  assert.deepEqual(calls.find((c) => c.path.endsWith("stopSubagent"))?.args, [PARENT, "sub-1"]);
});

void it("shows the related chats when the chat has no background work", async () => {
  family = {
    mergeBackInto: "p",
    members: [
      member("p", { relation: "parent", status: "idle", title: "Origin" }),
      member("f", { relation: "fork", status: "idle", title: "Branch" }),
      member("s", { relation: "fork", sideChat: true, status: "idle" }),
      member("gone", { relation: "transfer", exists: false, title: null }),
    ],
  };
  const host = await show(PARENT);
  await until(() => row(host, "p") !== null, "the parent shows");
  assert.deepEqual(
    [...host.querySelectorAll("[data-subagent]")].map((el) => el.getAttribute("data-subagent")),
    ["p", "f"],
  );
  await act(async () => host.querySelector<HTMLElement>('[data-opens="p"]')!.click());
  assert.deepEqual(opened, ["/chat?chat=p"]);
});

void it("a fork gives its answer back to the chat it came from, and a refusal says when it can", async () => {
  family = {
    mergeBackInto: "p",
    members: [
      member("p", { relation: "parent", status: "idle", title: "Origin" }),
      member("f", { relation: "fork", status: "idle", title: "Branch" }),
    ],
  };
  const host = await show(PARENT);
  await until(() => row(host, "p") !== null, "the parent shows");
  const label = formatMsg("chat_family.merge_back" as never, { title: "Origin" });
  const buttons = () => [...host.querySelectorAll<HTMLButtonElement>("button")].filter((b) => b.getAttribute("aria-label") === label);
  assert.equal(buttons().length, 1, host.innerHTML);
  assert.ok(row(host, "p")!.contains(buttons()[0]!));
  await act(async () => buttons()[0]!.click());
  await until(() => toasts.length === 1, "it says the result");
  assert.deepEqual(calls.find((c) => c.path.endsWith("/mergeBack"))?.args, [PARENT]);
  mergeRefused = true;
  await act(async () => buttons()[0]!.click());
  await until(() => toasts.length === 2, "it says the refusal");
  assert.deepEqual(toasts, [msg("chat_family.merged" as never), msg("side_chats.add_refused" as never)]);
});

void it("a merge that ends after the person left the tab opens no other chat", async () => {
  family = { mergeBackInto: "p", members: [member("p", { relation: "parent", status: "idle", title: "Origin" })] };
  mergeRefused = false;
  toasts.length = 0;
  let release = () => {};
  mergeGate = new Promise((resolve) => (release = resolve));
  const host = await show(PARENT);
  await until(() => row(host, "p") !== null, "the parent shows");
  const label = formatMsg("chat_family.merge_back" as never, { title: "Origin" });
  await act(async () => host.querySelector<HTMLElement>(`button[aria-label="${label}"]`)!.click());
  await roots.pop()!();
  release();
  mergeGate = null;
  await until(() => toasts.length === 1, "it says the result");
  assert.deepEqual(toasts, [msg("chat_family.merged" as never)]);
  assert.deepEqual(opened, []);
});

void it("the tab's name counts an agent that works in a chat of its own", async () => {
  family = { mergeBackInto: null, members: [agent] };
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  const ctx = { chatKey: PARENT, conversationId: PARENT, background: { runs: [], refresh() {} } } as unknown as TabContext;
  const { Label } = tab.subagentsTab;
  await act(async () => root.render(<Label ctx={ctx} tab={{ id: "t", kind: "subagents", ref: null } as never} active />));
  roots.push(async () => {
    await act(async () => root.unmount());
    host.remove();
  });
  await until(() => host.querySelector("[data-working-dot]") !== null, "the working dot shows");
});

void it("says that the read failed, without the engine's words", async () => {
  family = null;
  const host = await show(PARENT);
  await until(() => host.textContent!.includes(msg("artifacts.jobs_tab.load_failed")), "it says so");
  assert.ok(!host.textContent!.includes("raw words"));
});

void it("asks nothing for a chat that the engine does not hold", async () => {
  await show("another-chat");
  await act(async () => new Promise((resolve) => setTimeout(resolve, 50)));
  assert.deepEqual(calls, []);
});

void it("says of a working agent whether it wakes this chat or this chat waits for it", async () => {
  family = {
    mergeBackInto: null,
    members: [
      member("wakes", { wakesParent: "always" }),
      member("awaited", { wakesParent: "settled_only" }),
      member("unknown", { wakesParent: null }),
      member("ended", { wakesParent: "always", status: "completed" }),
    ],
  };
  const host = await show(PARENT);
  await until(() => row(host, "wakes") !== null, "the agents show");
  const detail = (id: string) => row(host, id)!.querySelector("[data-detail]")?.textContent ?? null;
  assert.equal(detail("wakes"), msg("agent.family.wakes" as never));
  assert.equal(detail("awaited"), msg("agent.family.awaited" as never));
  assert.equal(detail("unknown"), null);
  assert.equal(detail("ended"), null);
});

const nativeCall = {
  id: "card-2",
  tool: "subagent",
  reason: "",
  status: "done",
  startedAt: Date.now(),
  payload: { arguments: { prompt: "Look around" } },
} as unknown as AgentToolCall;
const publishNative = () =>
  tab.publishSubagents({
    items: [{ call: nativeCall, children: [] }],
    shells: [],
    canStop: () => false,
    stop: () => {},
    stopAll: () => {},
    formatElapsed: String,
  } as never);
const runsOn = (account: string) =>
  noteEngineChat({ id: PARENT, title: "Main", status: "idle", sideChat: false, parentId: null, model: { account, model: "m" } } as unknown as ChatSummary);
const workButton = (host: HTMLElement) =>
  host.querySelector<HTMLElement>(`[aria-label="${msg("agent.native_work.title" as never)}"]`);
const inDialog = () => document.querySelector<HTMLElement>("[data-native-work]")?.textContent ?? "";

void it("shows what the subagents of a native call did, and reads it only while the dialog is open", async () => {
  runsOn("antigravity");
  family = { mergeBackInto: null, members: [member("native-1", { relation: "subagent", cardId: "card-2", status: "completed" })] };
  work = [
    {
      conversationId: "raw-conversation-id",
      role: "Scout",
      prompt: "Find the tests",
      truncated: true,
      steps: [
        { index: 4, type: "RUN_COMMAND", status: "DONE", text: "3 files", toolCalls: [{ name: "shell", input: "ls" }] },
        { index: 5, type: "THINK", status: "RUNNING", text: null, toolCalls: [] },
      ],
    },
    { conversationId: "c2", role: "", prompt: "Wait", truncated: false, steps: null },
  ];
  publishNative();
  const host = await show(PARENT, "card-2");
  await until(() => workButton(host) !== null, "the button shows");
  const reads = () => calls.filter((c) => c.path.endsWith("/nativeWork"));
  assert.equal(reads().length, 0);
  await act(async () => workButton(host)!.click());
  await until(() => inDialog().includes("Scout"), "the work shows");
  assert.deepEqual(reads()[0]!.args, ["native-1"]);
  for (const text of ["Find the tests", "Run command", "shell ls", "3 files", "Think · Running", msg("agent.native_work.truncated" as never), msg("agent.native_work.no_steps" as never)])
    assert.ok(inDialog().includes(text), text);
  assert.ok(!inDialog().includes("raw-conversation-id"));

  const refresh = [...document.querySelectorAll("button")].find((b) => b.textContent === msg("agent.native_work.refresh" as never))!;
  work = [];
  await act(async () => refresh.click());
  await until(() => inDialog() === msg("agent.native_work.empty" as never), "it says that there is no record");
  work = null;
  await act(async () => refresh.click());
  await until(() => inDialog() === msg("agent.native_work.failed" as never), "it says the failure in its own words");
});

void it("has no such button for a CLI that keeps no log of its subagents", async () => {
  runsOn("codex");
  family = { mergeBackInto: null, members: [member("native-1", { relation: "subagent", cardId: "card-2" })] };
  publishNative();
  const host = await show(PARENT, "card-2");
  await until(() => calls.some((c) => c.path.endsWith("/family")), "the family is read");
  await act(async () => new Promise((resolve) => setTimeout(resolve, 30)));
  assert.equal(workButton(host), null);
});
