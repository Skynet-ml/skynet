/*
 * Mounts the schedule card, the strip and the Scheduled turn in jsdom.
 * schedules.render.test.ts runs this file through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, beforeEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { AgentToolCall } from "@/shared/ui/agent/types";
import type { ChatSchedule } from "../lib/chat-schedules";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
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
  HTMLInputElement: dom.window.HTMLInputElement,
  customElements: dom.window.customElements,
  HTMLStyleElement: dom.window.HTMLStyleElement,
  DocumentFragment: dom.window.DocumentFragment,
  ShadowRoot: dom.window.ShadowRoot,
  SVGElement: dom.window.SVGElement,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  sessionStorage: dom.window.sessionStorage,
  localStorage: dom.window.localStorage,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
  Element: dom.window.Element,
  Node: dom.window.Node,
  MouseEvent: dom.window.MouseEvent,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: (cb: FrameRequestCallback) => setTimeout(() => cb(0), 0),
  cancelAnimationFrame: (id: number) => clearTimeout(id),
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");


registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});

const { createRoot } = await import("react-dom/client");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { ScheduleCard } = await import("./ScheduleCard");
const { ScheduleStrip } = await import("./ScheduleStrip");
const { refreshSchedules } = await import("../lib/chat-schedules-api");
const { UserBubble } = await import("@/shared/ui/agent/user-bubble");

const mounted = new Set<{ unmount: () => void }>();

// A failed test leaves its tree mounted, and the poll of the store then keeps
// the process open. Never call process.exit() here: it hides the failure.
after(async () => {
  await React.act(async () => {
    for (const root of mounted) root.unmount();
  });
  dom.window.close();
});

const loop: ChatSchedule = {
  id: "s1",
  conversation_id: "c1",
  title: "Build check",
  prompt: "Check the build",
  kind: "interval",
  target: "chat",
  interval_seconds: 600,
  rule: null,
  timezone: "UTC",
  status: "active",
  reason: null,
  running: false,
  next_at: "2026-12-23T10:00:00Z",
  last_run_at: null,
  last_conversation_id: null,
  run_count: 2,
  max_runs: 100,
  ends_at: "2026-12-30T10:00:00Z",
  daily_limit_cents: 500,
  spent_today_cents: 12,
  total_cents: 12,
  last_error: null,
  needs_user: false,
  trust_mode: "supervised",
  created_at: "2026-12-23T09:00:00Z",
};

let server: ChatSchedule[] = [];
let sent: Array<{ method: string; path: string; body: unknown }> = [];
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const { pathname } = new URL(String(input), "https://example.test");
  const method = init?.method ?? "GET";
  if (method === "GET") return Response.json(server);
  sent.push({ method, path: pathname, body: init?.body ? JSON.parse(String(init.body)) : null });
  if (method === "DELETE") {
    server = [];
    return new Response(null, { status: 204 });
  }
  if (pathname.endsWith("/pause")) server = [{ ...server[0]!, status: "paused", reason: "user" }];
  return Response.json(server[0]);
}) as typeof fetch;

beforeEach(async () => {
  server = [loop];
  sent = [];
  await refreshSchedules("local");
});

const tick = () => React.act(() => new Promise((r) => setTimeout(r, 30)));

async function mount(node: React.ReactNode) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  mounted.add(root);
  await React.act(async () => root.render(<TooltipProvider>{node}</TooltipProvider>));
  await tick();
  const unmount = async () => {
    mounted.delete(root);
    await React.act(async () => root.unmount());
  };
  return { container, unmount };
}

const button = (root: ParentNode, label: string) =>
  [...root.querySelectorAll<HTMLButtonElement>("button")].find(
    (b) => (b.getAttribute("aria-label") ?? b.textContent) === label,
  );
const click = async (el: HTMLElement | undefined) => {
  assert.ok(el);
  await React.act(async () => el.click());
  await tick();
};

const call = (result: unknown): AgentToolCall =>
  ({
    id: "t1",
    tool: "create_schedule",
    status: "done",
    payload: { arguments: { title: "Build check" }, result },
  }) as unknown as AgentToolCall;

void test("the card says what runs, how often, when, and its limits", async () => {
  const { container, unmount } = await mount(<ScheduleCard call={call({ schedule: loop })} />);
  const text = container.textContent ?? "";
  for (const part of ["Build check", "Every 10 minutes", "Next run:", "Runs: 2 of 100", "Ends "]) {
    assert.ok(text.includes(part), `${part} in ${text}`);
  }
  assert.match(text, /Today: \$0\.12 of \$5/);
  await unmount();
});

void test("a refusal shows no schedule card", async () => {
  const { container, unmount } = await mount(<ScheduleCard call={call({ error: "no" })} />);
  assert.equal(button(container, "Pause"), undefined);
  await unmount();
});

void test("Pause goes to the server and the card then offers Resume", async () => {
  const { container, unmount } = await mount(<ScheduleCard call={call({ schedule: loop })} />);
  await click(button(container, "Pause"));
  assert.deepEqual(sent, [{ method: "POST", path: "/chat-schedules/s1/pause", body: null }]);
  assert.ok(button(container, "Resume"));
  assert.ok(container.textContent?.includes("You paused it."));
  await unmount();
});

void test("Delete asks first, and the card then says Deleted", async () => {
  const { container, unmount } = await mount(<ScheduleCard call={call({ schedule: loop })} />);
  await click(button(container, "Delete"));
  assert.deepEqual(sent, []);
  const dialog = document.querySelector<HTMLElement>("[role=alertdialog],[role=dialog]");
  assert.ok(dialog);
  await click(button(dialog, "Delete"));
  assert.deepEqual(sent, [{ method: "DELETE", path: "/chat-schedules/s1", body: null }]);
  assert.ok(container.textContent?.includes("Deleted"));
  await unmount();
});

void test("a cleared limit goes out as null and an untouched one stays out", async () => {
  const { container, unmount } = await mount(<ScheduleCard call={call({ schedule: loop })} />);
  await click(button(container, "Change end and limits"));
  const daily = container.querySelector<HTMLInputElement>("input[aria-label='Daily limit ($)']");
  assert.ok(daily);
  const set = Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!;
  await React.act(async () => {
    daily.focus();
    set.call(daily, "");
    daily.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    daily.blur();
  });
  await click(button(container, "Save"));
  assert.deepEqual(sent, [
    { method: "PATCH", path: "/chat-schedules/s1", body: { daily_limit_cents: null } },
  ]);
  await unmount();
});

void test("the strip shows this chat's schedules only, and Stop while one runs", async () => {
  server = [{ ...loop, running: true }, { ...loop, id: "s2", conversation_id: "c2", title: "Else" }];
  await refreshSchedules("local");
  const strip = (id: string) => (
    <ScheduleStrip conversationId={id} streaming={false} onOpenChat={() => {}} />
  );
  const shown = await mount(strip("c1"));
  assert.ok(shown.container.textContent?.includes("Running now"));
  assert.ok(!shown.container.textContent?.includes("Else"));
  await click(button(shown.container, "Stop"));
  assert.equal(sent[0]?.path, "/chat-schedules/s1/stop");
  await shown.unmount();
  const empty = await mount(strip("c3"));
  assert.equal(empty.container.textContent, "");
  await empty.unmount();
});

void test("a turn that a schedule started is labelled and is not the user's message", async () => {
  const { container, unmount } = await mount(
    <UserBubble content="Check the build" scheduled={{ title: "Build check" }} editable />,
  );
  assert.ok(container.textContent?.includes("Scheduled: Build check"));
  assert.equal(button(container, "Edit"), undefined);
  await unmount();
});
