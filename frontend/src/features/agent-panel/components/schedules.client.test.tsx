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
import { formatTemplate } from "@/shared/lib/i18n";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { ScheduleRule } from "@/shared/types/continuous";
import type { AgentToolCall } from "@/shared/ui/agent/types";
import type { ChatSchedule } from "../lib/chat-schedules";
import type { CliSchedule } from "../lib/cli-schedules-api";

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
  PointerEvent: dom.window.PointerEvent,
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
  NodeFilter: dom.window.NodeFilter,
  MouseEvent: dom.window.MouseEvent,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: (cb: FrameRequestCallback) => setTimeout(() => cb(0), 0),
  cancelAnimationFrame: (id: number) => clearTimeout(id),
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");


// jsdom has neither; an opening dropdown calls both.
Object.assign(dom.window.Element.prototype, {
  scrollIntoView() {},
  hasPointerCapture: () => false,
});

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
const { SchedulesDialog } = await import("./SchedulesDialog");
const { refreshSchedules } = await import("../lib/chat-schedules-api");
const { UserBubble } = await import("@/shared/ui/agent/user-bubble");
const { ChatSourceContext } = await import("./JobSummaryCard");
const { repeatText } = await import("./ScheduleItem");
const { msg } = await import("@/shared/lib/messages");
const { browserTimeZone } = await import("@/shared/lib/schedule-rule");
const { toast } = await import("react-toastify");
const { rememberWait } = await import("@/shared/lib/wait-estimate");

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
  run_waits: false,
  ends_at: "2027-01-22T10:00:00Z",
  total_cents: 12,
  last_error: null,
  needs_user: false,
  trust_mode: "supervised",
  created_at: "2026-12-23T09:00:00Z",
  runs: [],
};

let server: ChatSchedule[] = [];
let sent: Array<{ method: string; path: string; body: unknown }> = [];
let reads = 0;
/** A read takes the rows of now and answers after this; a delete and a pause wait for it too. */
let gate: Promise<void> | null = null;
let refuse = 0;
let unreadable = false;
/** The prompts that Claude Code scheduled for itself; null while a turn runs. */
let cliPrompts: CliSchedule[] | null = [];
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const { pathname } = new URL(String(input), "https://example.test");
  const method = init?.method ?? "GET";
  if (method === "GET" && pathname.endsWith("/cli-schedules")) return Response.json({ prompts: cliPrompts });
  if (method === "GET") {
    reads += 1;
    if (unreadable) await gate;
    if (unreadable) return Response.json({ detail: "Down" }, { status: 500 });
    const answer = Response.json(server);
    await gate;
    return answer;
  }
  // The engine is off here: its own tasks have their own test.
  if (pathname.startsWith("/local/engine/"))
    return Response.json({ code: "disconnected", reason: "off" }, { status: 503 });
  sent.push({ method, path: pathname, body: init?.body ? JSON.parse(String(init.body)) : null });
  if (method === "DELETE" || pathname.endsWith("/pause")) await gate;
  if (refuse) return Response.json({ detail: "Not there" }, { status: refuse });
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
  gate = null;
  refuse = 0;
  unreadable = false;
  cliPrompts = [];
  await refreshSchedules("local");
  reads = 0;
});

const tick = () => React.act(() => new Promise((r) => setTimeout(r, 30)));

async function mount(node: React.ReactNode) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  mounted.add(root);
  const show = async (next: React.ReactNode) => {
    await React.act(async () => root.render(<TooltipProvider>{next}</TooltipProvider>));
    await tick();
  };
  await show(node);
  const unmount = async () => {
    mounted.delete(root);
    await React.act(async () => root.unmount());
  };
  return { container, show, unmount };
}

const button = (root: ParentNode, label: string) =>
  [...root.querySelectorAll<HTMLButtonElement>("button")].find(
    (b) => (b.getAttribute("aria-label") ?? b.textContent) === label,
  );
/** The on/off switch of the shared schedule panel. */
const toggle = (root: ParentNode) =>
  root.querySelector<HTMLButtonElement>("[role=switch]") ?? undefined;
const isOn = (root: ParentNode) => toggle(root)?.getAttribute("aria-checked");
/** All words, with those that only a hint's label holds. */
const words = (root: ParentNode) =>
  [
    root.textContent,
    ...[...root.querySelectorAll("button[aria-label]")].map((b) => b.getAttribute("aria-label")),
  ].join(" ");
const click = async (el: HTMLElement | undefined) => {
  assert.ok(el);
  await React.act(async () => el.click());
  await tick();
};

const press = (el: Element, key: string) =>
  React.act(async () => {
    el.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key, bubbles: true }));
  });
/** Chooses how often the schedule repeats, in the editor's dropdown. */
async function pickRepeat(root: ParentNode, name: string) {
  await press(root.querySelector("[role=combobox][aria-label='Schedule']")!, "ArrowDown");
  await tick();
  const option = [...document.querySelectorAll("[role=option]")].find(
    (el) => el.textContent === name,
  );
  assert.ok(option, name);
  await press(option, "Enter");
  await tick();
}
/** The editor's heading: the times that it edits, in words. */
const heading = (root: ParentNode) => root.querySelector("[aria-live=polite]")?.textContent;
const toasts = () => {
  const shown: unknown[] = [];
  const { success, error } = toast;
  toast.success = ((text: unknown) => shown.push(text)) as unknown as typeof toast.success;
  toast.error = ((text: unknown) => shown.push(text)) as unknown as typeof toast.error;
  return { shown, restore: () => Object.assign(toast, { success, error }) };
};

const call = (result: unknown): AgentToolCall =>
  ({
    id: "t1",
    tool: "create_schedule",
    status: "done",
    payload: { arguments: { title: "Build check" }, result },
  }) as unknown as AgentToolCall;

void test("a list that did not load offers to try again", async (t) => {
  // This test is the first one: the store of the hosted side has no list yet.
  unreadable = true;
  // A read that usually takes a minute has 40 s left, so its progress shows at once.
  rememberWait("schedules:hosted", 60_000);
  const release = closeGate();
  // Another view started the read 20 s before the dialog opens.
  void refreshSchedules("hosted");
  await tick();
  const now = Date.now;
  t.mock.method(Date, "now", () => now() + 20_000);
  const { unmount } = await mount(
    <SchedulesDialog open onOpenChange={() => {}} source="hosted" onOpenChat={() => {}} />,
  );
  const dialog = document.querySelector("[role=dialog]")!;
  await React.act(() => new Promise((r) => setTimeout(r, 600)));
  assert.match(
    dialog.textContent ?? "",
    /about (39|40) sec left/,
    "the time counts from the start of the read",
  );
  const bones = dialog.querySelector("[role=status]");
  assert.equal(bones?.querySelectorAll("dl").length, 2, "bones of two schedules");
  assert.ok(!bones?.querySelector("button"), "nothing to press in the bones");
  release();
  await tick();
  assert.match(dialog.querySelector("[role=alert]")?.textContent ?? "", /did not load/);
  await click(button(dialog, "Try again"));
  assert.ok(dialog.querySelector("[role=alert]"), "a second failure says so again");
  unreadable = false;
  await click(button(dialog, "Try again"));
  assert.ok(!dialog.querySelector("[role=alert]"));
  assert.match(dialog.textContent ?? "", /Build check/);
  await unmount();
});

void test("the card says what runs, how often, when, and when it ends", async () => {
  const { container, unmount } = await mount(<ScheduleCard call={call({ schedule: loop })} />);
  const text = words(container);
  for (const part of ["Build check", "Every 10 minutes", "Next run:", "Ends "]) {
    assert.ok(text.includes(part), `${part} in ${text}`);
  }
  await unmount();
});

void test("a refusal shows no schedule card", async () => {
  const { container, unmount } = await mount(<ScheduleCard call={call({ error: "no" })} />);
  assert.ok(!toggle(container));
  await unmount();
});

void test("the switch pauses on the server, says why, and then resumes", async () => {
  const { container, unmount } = await mount(<ScheduleCard call={call({ schedule: loop })} />);
  await click(toggle(container));
  assert.deepEqual(sent, [{ method: "POST", path: "/chat-schedules/s1/pause", body: null }]);
  assert.equal(isOn(container), "false");
  assert.ok(container.textContent?.includes("You paused it."));
  await click(toggle(container));
  assert.equal(sent[1]?.path, "/chat-schedules/s1/resume");
  await unmount();
});

void test("the switch moves at once, takes one click at a time, and goes back when the pause fails", async () => {
  const said = toasts();
  const { container, unmount } = await mount(<ScheduleCard call={call({ schedule: loop })} />);
  const open = closeGate();
  await click(toggle(container));
  assert.equal(isOn(container), "false", "before the answer");
  assert.equal(toggle(container)!.disabled, false, "the moved switch keeps its color");
  assert.ok(!container.textContent?.includes("You paused it."), "the words wait for the server");
  await click(toggle(container));
  assert.equal(sent.length, 1);
  refuse = 500;
  await React.act(async () => open());
  await tick();
  assert.equal(isOn(container), "true");
  assert.deepEqual(said.shown, ["Not there"]);
  said.restore();
  await unmount();
});

void test("a second click on Delete now does nothing while the delete goes on", async () => {
  const { container, unmount } = await mount(<ScheduleCard call={call({ schedule: loop })} />);
  await click(button(container, "Delete schedule"));
  const open = closeGate();
  await click(button(container, "Delete now"));
  assert.equal(button(container, "Delete now")?.disabled, true);
  await click(button(container, "Delete now"));
  assert.equal(sent.length, 1);
  await React.act(async () => open());
  await unmount();
});

void test("Delete asks first, and the card then says Deleted", async () => {
  const { container, unmount } = await mount(<ScheduleCard call={call({ schedule: loop })} />);
  await click(button(container, "Delete schedule"));
  assert.deepEqual(sent, []);
  await click(button(container, "Delete now"));
  assert.deepEqual(sent, [{ method: "DELETE", path: "/chat-schedules/s1", body: null }]);
  assert.ok(container.textContent?.includes("Deleted"));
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

void test("the strip of a local chat shows Claude Code's own prompts and stops all of them", async () => {
  const path = "/optimizations/generalist-agent/cli-schedules";
  const strip = (id: string, streaming = false) => (
    <ScheduleStrip conversationId={id} streaming={streaming} onOpenChat={() => {}} />
  );
  cliPrompts = [
    { id: "p1", prompt: "Look at the deploy", fires_at: null, recurring: true, schedule: "Every 5 minutes" },
    { id: "p2", prompt: "Read the logs", fires_at: 1_798_000_000, recurring: false, schedule: "" },
  ];
  const env = dom.window as unknown as { __APP_ENV__?: unknown };
  const hosted = await mount(strip("c3"));
  assert.equal(hosted.container.textContent, "", "a hosted app has no CLI to ask");
  await hosted.unmount();
  env.__APP_ENV__ = { apiUrl: "https://example.test", appVersion: "0", localMode: true };
  try {
    const { container, show, unmount } = await mount(strip("c3"));
    const text = () => container.textContent ?? "";
    assert.match(text(), /Look at the deploy.*Every 5 minutes.*Read the logs.*Next run/);

    // A turn holds the CLI: the server gives no list, and the last one stays.
    cliPrompts = null;
    await show(strip("c3", true));
    assert.equal(button(container, msg("chat_schedule.cli.stop"))?.disabled, true);
    await show(strip("c3"));
    assert.match(text(), /Look at the deploy/);

    await click(button(container, msg("chat_schedule.cli.stop")));
    assert.ok(text().includes(msg("chat_schedule.cli.stop_note")));
    assert.deepEqual(sent, []);
    refuse = 409;
    await click(button(container, msg("chat_schedule.cli.stop_confirm")));
    assert.match(text(), /Look at the deploy/, "a turn that runs keeps them");
    refuse = 0;
    if (!button(container, msg("chat_schedule.cli.stop_confirm")))
      await click(button(container, msg("chat_schedule.cli.stop")));
    await click(button(container, msg("chat_schedule.cli.stop_confirm")));
    assert.deepEqual(sent.map(({ method, path: to }) => [method, to]), [["DELETE", path], ["DELETE", path]]);
    assert.doesNotMatch(text(), /Look at the deploy/);

    // The end of a turn reads the list again.
    cliPrompts = [{ id: "p3", prompt: "New one", fires_at: null, recurring: true, schedule: "Hourly" }];
    await show(strip("c3", true));
    assert.doesNotMatch(text(), /New one/);
    await show(strip("c3"));
    assert.match(text(), /New one/);
    await unmount();
  } finally {
    delete env.__APP_ENV__;
  }
});

void test("a turn that a schedule started is labelled and is not the user's message", async () => {
  const { container, unmount } = await mount(
    <UserBubble content="Check the build" scheduled={{ title: "Build check" }} onRewind={() => {}} />,
  );
  assert.ok(container.textContent?.includes("Scheduled: Build check"));
  assert.equal(container.querySelector('[aria-label="Edit from here"]'), null);
  await unmount();
});

const cardText = async (schedule: ChatSchedule) => {
  server = [schedule];
  await refreshSchedules("local");
  const { container, unmount } = await mount(<ScheduleCard call={call({ schedule })} />);
  const text = words(container);
  await unmount();
  return text;
};
const strip = (streaming = false) => (
  <ScheduleStrip conversationId="c1" streaming={streaming} onOpenChat={() => {}} />
);
/** A gate for the reads, and the call that opens it. */
function closeGate() {
  let open = () => {};
  gate = new Promise((resolve) => (open = resolve));
  return () => {
    gate = null;
    open();
  };
}

void test("the card and the strip name the permission mode", async () => {
  const full = { ...loop, trust_mode: "full_access" } as ChatSchedule;
  assert.match(await cardText(full), /Every 10 minutes · Full access/);
  const { container, unmount } = await mount(strip());
  assert.match(container.textContent ?? "", /Every 10 minutes · Full access/);
  await unmount();
});

void test("a low balance promises only the next run, not a resume", async () => {
  const text = await cardText({ ...loop, reason: "balance" } as ChatSchedule);
  assert.match(text, /The balance is too low\. Add funds; it tries again at the next run\./);
  const ended = { ...loop, kind: "once", status: "ended", next_at: null } as ChatSchedule;
  assert.match(
    await cardText({ ...ended, reason: "balance" }),
    /The balance is too low\. Add funds, then resume it\./,
  );
  assert.match(await cardText({ ...ended, reason: "missed" }), /It missed its time\./);
  assert.match(
    await cardText({ ...ended, reason: "usage_limit" }),
    /The usage limit is reached\. Resume it later\./,
  );
});

void test("the last error shows as plain words, never as a code", async () => {
  const paused = { ...loop, status: "paused", reason: "stopped" } as ChatSchedule;
  const late = await cardText({ ...paused, last_error: "timeout" });
  assert.match(late, /The run took too long and was stopped\./);
  assert.doesNotMatch(late, /timeout/);
  assert.match(
    await cardText({ ...paused, last_error: "interrupted" }),
    /The run was interrupted\./,
  );
  const raw = await cardText({ ...paused, last_error: "HTTP 500: boom" });
  assert.match(raw, /The run had an error\./);
  assert.doesNotMatch(raw, /boom/);
});

void test("Pause before the first read answers shows Resume, never Deleted", async () => {
  const release = closeGate();
  const { container, unmount } = await mount(
    <ChatSourceContext.Provider value="hosted">
      <ScheduleCard call={call({ schedule: loop })} />
    </ChatSourceContext.Provider>,
  );
  await click(toggle(container));
  assert.doesNotMatch(container.textContent ?? "", /Deleted/);
  await React.act(async () => release());
  await tick();
  assert.equal(isOn(container), "false");
  assert.doesNotMatch(container.textContent ?? "", /Deleted/);
  await unmount();
});

void test("a changed schedule that the list does not hold joins it", async () => {
  server = [];
  await refreshSchedules("local");
  const release = closeGate();
  const { container, unmount } = await mount(<ScheduleCard call={call({ schedule: loop })} />);
  server = [loop];
  await click(toggle(container));
  assert.equal(isOn(container), "false");
  await React.act(async () => release());
  await tick();
  assert.equal(isOn(container), "false");
  await unmount();
});

void test("a refused action says why and reads the schedules again", async () => {
  const shown: unknown[] = [];
  const original = toast.error;
  toast.error = ((text: unknown) => shown.push(text)) as unknown as typeof toast.error;
  const { container, unmount } = await mount(strip());
  try {
    reads = 0;
    refuse = 404;
    server = [];
    await click(toggle(container));
    assert.deepEqual(shown, ["Not there"]);
    assert.equal(reads, 1);
    assert.equal(container.textContent, "");
  } finally {
    toast.error = original;
    await unmount();
  }
});

const daily = {
  ...loop,
  kind: "calendar",
  interval_seconds: null,
  timezone: "Asia/Tokyo",
  rule: { frequency: "daily", every: 1, time: "09:00", weekdays: [], month_day: null },
} as unknown as ChatSchedule;

void test("a calendar rule names its zone, as a scheduled optimization does", async () => {
  assert.ok((await cardText(daily)).includes("(Asia/Tokyo)"));
});

void test("the pencil opens the shared editor, and Save sends the rule", async () => {
  server = [daily];
  await refreshSchedules("local");
  const { container, unmount } = await mount(<ScheduleCard call={call({ schedule: daily })} />);
  await click(button(container, "Edit"));
  assert.ok(container.querySelector("[aria-label='Schedule']"));
  assert.doesNotMatch(words(container), /[Cc]heck schedule|No check/);
  await pickRepeat(container, "Hourly");
  await click(button(container, "Save schedule"));
  assert.deepEqual(sent, [
    {
      method: "PUT",
      path: "/chat-schedules/s1/schedule",
      body: { ...daily.rule, frequency: "hourly", every: 1, timezone: "Asia/Tokyo" },
    },
  ]);
  assert.ok(button(container, "Edit"), "the editor closes after the answer");
  await unmount();
});

void test("a schedule switches between one time and a repeat in the same editor", async () => {
  const once = {
    ...loop,
    kind: "once",
    interval_seconds: null,
    ends_at: null,
    next_at: "2099-01-02T10:00:00Z",
  } as ChatSchedule;
  for (const [schedule, pick, frequency] of [
    [once, "Daily", "daily"],
    [daily, "Once", "once"],
  ] as const) {
    server = [schedule];
    sent = [];
    await refreshSchedules("local");
    const { container, unmount } = await mount(<ScheduleCard call={call({ schedule })} />);
    await click(button(container, "Edit"));
    await pickRepeat(container, pick);
    await click(button(container, "Save schedule"));
    assert.equal((sent[0]?.body as { frequency: string }).frequency, frequency);
    await unmount();
  }
});

void test("a refused time stays open in the editor", async () => {
  const original = toast.error;
  toast.error = (() => 0) as unknown as typeof toast.error;
  const { container, unmount } = await mount(<ScheduleCard call={call({ schedule: loop })} />);
  try {
    await click(button(container, "Edit"));
    await pickRepeat(container, "Daily");
    refuse = 422;
    await click(button(container, "Save schedule"));
    assert.equal((sent[0]?.body as { timezone: string }).timezone, browserTimeZone());
    assert.ok(button(container, "Save schedule"));
  } finally {
    toast.error = original;
    await unmount();
  }
});

void test("only repeating times that still run can change", async () => {
  const fixed: Array<Partial<ChatSchedule>> = [
    { kind: "self_paced", interval_seconds: null },
    { status: "ended", reason: "expired" },
  ];
  for (const state of fixed) {
    const schedule = { ...loop, ...state } as ChatSchedule;
    server = [schedule];
    await refreshSchedules("local");
    const { container, unmount } = await mount(<ScheduleCard call={call({ schedule })} />);
    assert.ok(!button(container, "Edit"), JSON.stringify(state));
    await unmount();
  }
});

void test("a one-time run takes a new time also while it goes on", async () => {
  const schedule = {
    ...loop,
    kind: "once",
    interval_seconds: null,
    ends_at: null,
    next_at: null,
    last_run_at: "2099-01-02T10:00:00Z",
    running: true,
  } as ChatSchedule;
  server = [schedule];
  await refreshSchedules("local");
  const { container, unmount } = await mount(<ScheduleCard call={call({ schedule })} />);
  assert.ok(button(container, "Edit"));
  await unmount();
});

void test("a running schedule offers Stop, and a finished one-time run neither", async () => {
  const at = async (state: Partial<ChatSchedule>) => {
    const schedule = { ...loop, ...state } as ChatSchedule;
    server = [schedule];
    await refreshSchedules("local");
    const { container, unmount } = await mount(<ScheduleCard call={call({ schedule })} />);
    const seen = [Boolean(button(container, "Stop")), Boolean(toggle(container))];
    await unmount();
    return seen;
  };
  assert.deepEqual(await at({ running: true }), [true, false]);
  assert.deepEqual(await at({}), [false, true]);
  assert.deepEqual(await at({ kind: "once", status: "ended", reason: "done" }), [false, false]);
});

void test("Run now asks the server, and waits while a run waits or goes on", async () => {
  const { container, unmount } = await mount(<ScheduleCard call={call({ schedule: loop })} />);
  await click(button(container, "Run now"));
  assert.deepEqual(sent, [{ method: "POST", path: "/chat-schedules/s1/run", body: null }]);
  for (const state of [{ run_waits: true }, { running: true }]) {
    server = [{ ...loop, ...state }];
    await React.act(() => refreshSchedules("local"));
    assert.equal(button(container, "Run now")?.disabled, true, JSON.stringify(state));
  }
  await unmount();
});

void test("a run that the user started and that waits says so", async () => {
  assert.match(await cardText({ ...loop, run_waits: true }), /waits for its turn/);
  assert.doesNotMatch(await cardText(loop), /waits for its turn/);
});

void test("the last runs say in words how each one ended", async () => {
  const run = { by_hand: false, error: null, conversation_id: null };
  const text = await cardText({
    ...loop,
    last_error: "HTTP 500: boom",
    runs: [
      { ...run, at: "2026-12-23T09:50:00Z", outcome: null, by_hand: true },
      { ...run, at: "2026-12-23T09:40:00Z", outcome: "ok" },
      { ...run, at: "2026-12-23T09:30:00Z", outcome: "failed", error: "HTTP 500: boom" },
      { ...run, at: "2026-12-23T09:20:00Z", outcome: "failed", error: "timeout" },
      { ...run, at: "2026-12-23T09:10:00Z", outcome: "usage_limit", error: "usage_limit" },
      { ...run, at: "2026-12-23T09:00:00Z", outcome: "skipped" },
    ],
  });
  for (const part of [
    "Last runs",
    "Started by hand",
    "Waiting",
    "Succeeded",
    "The run had an error.",
    "The run took too long",
    "Usage limit reached",
    "Skipped",
  ]) {
    assert.ok(text.includes(part), `${part} in ${text}`);
  }
  assert.doesNotMatch(text, /boom|usage_limit|timeout/);
  // The schedule goes on after a failed run.
  assert.match(text, /Next run: /);
});

void test("a run in its own chat opens that chat from the list", async () => {
  const opened: string[] = [];
  server = [
    {
      ...loop,
      target: "new_chat",
      runs: [
        {
          at: "2026-12-23T09:40:00Z",
          by_hand: false,
          outcome: "ok",
          error: null,
          conversation_id: "c9",
        },
      ],
    },
  ];
  await refreshSchedules("local");
  const { container, unmount } = await mount(
    <ScheduleStrip conversationId="c1" streaming={false} onOpenChat={(id) => opened.push(id)} />,
  );
  await click(button(container, buildActiveCatalog("en")["chat_schedule.all"]!));
  const dialog = document.querySelector("[role=dialog]")!;
  const row = [...dialog.querySelectorAll("dl li")].find((li) =>
    li.textContent?.includes("Succeeded"),
  );
  await click(row?.querySelector<HTMLButtonElement>("button") ?? undefined);
  assert.equal(opened.length, 1);
  assert.match(opened[0]!, /c9$/);
  await unmount();
});

void test("the hourly limit and the end of a loop have their own words", async () => {
  assert.match(await cardText({ ...loop, reason: "hour_limit" }), /100 scheduled runs.*Next run: /);
  assert.match(
    await cardText({ ...loop, status: "ended", reason: "expired" }),
    /A loop ends after 30 days\./,
  );
});

void test("a finished one-time run takes a new time", async () => {
  const once = {
    ...loop,
    kind: "once",
    interval_seconds: null,
    status: "ended",
    reason: "done",
    next_at: null,
    ends_at: null,
    last_run_at: "2099-01-02T10:00:00Z",
  } as ChatSchedule;
  server = [once];
  await refreshSchedules("local");
  const { container, unmount } = await mount(<ScheduleCard call={call({ schedule: once })} />);
  await click(button(container, "Edit"));
  await click(button(container, "Next month"));
  const day = [...container.querySelectorAll<HTMLButtonElement>("button")].find(
    (b) => b.textContent?.trim() === "15" && !b.disabled,
  );
  await click(day);
  await click(button(container, "Save schedule"));
  assert.equal(sent[0]?.path, "/chat-schedules/s1/schedule");
  const body = sent[0]?.body as { frequency: string; extra: string[] };
  assert.equal(body.frequency, "once");
  assert.match(body.extra.join(), /^\d{4}-\d\d-15T10:00$/);
  await unmount();
});

void test("a one-time run shows its time in plain sight", async () => {
  const once = { ...loop, kind: "once", interval_seconds: null } as ChatSchedule;
  server = [once];
  await refreshSchedules("local");
  const { container, unmount } = await mount(<ScheduleCard call={call({ schedule: once })} />);
  assert.match(container.textContent ?? "", /Once on Dec 23, 2026 at 10:00/);
  await unmount();
});

const calendar = (rule: Partial<ScheduleRule>): Partial<ChatSchedule> => ({
  kind: "calendar",
  interval_seconds: null,
  timezone: "Asia/Tokyo",
  rule: {
    frequency: "daily",
    every: 1,
    time: "09:00",
    weekdays: [],
    month_day: 1,
    timezone: "Asia/Tokyo",
    ...rule,
  },
});
const oneTime: Partial<ChatSchedule> = { kind: "once", interval_seconds: null, ends_at: null };

/** Every shape of times that the server can hold and the user can open. */
const STORED: Record<string, Partial<ChatSchedule>> = {
  "a loop of 1 minute": { interval_seconds: 60 },
  "a loop of 10 minutes": { interval_seconds: 600 },
  "a loop of 90 minutes": { interval_seconds: 5400 },
  "a loop of 2 hours": { interval_seconds: 7200 },
  "a loop of 3 days": { interval_seconds: 259200 },
  "a paused loop": { status: "paused", reason: "user" },
  "every 5 hours": calendar({ frequency: "hourly", every: 5 }),
  "every 3 days": calendar({ every: 3 }),
  "several days of the week": calendar({ frequency: "weekly", weekdays: [0, 2, 6] }),
  "every second week": calendar({ frequency: "weekly", every: 2, weekdays: [3] }),
  "the 31st of the month": calendar({ frequency: "monthly", month_day: 31 }),
  "added and left-out days": calendar({ extra: ["2099-01-02T10:00"], skip: ["2099-01-03T09:00"] }),
  "added times under one hour apart": calendar({
    extra: ["2099-01-02T10:00", "2099-01-02T10:20"],
  }),
  "one time that comes": { ...oneTime, next_at: "2099-01-02T10:00:00Z" },
  "one time that waits for Resume": {
    ...oneTime,
    status: "paused",
    reason: "user",
    next_at: null,
    run_at: "2099-01-02T10:00:00Z",
  },
  "one time that ran": {
    ...oneTime,
    status: "ended",
    reason: "done",
    next_at: null,
    last_run_at: "2026-12-23T10:00:00Z",
  },
};

void test("the editor shows the stored times, and Save without a change keeps them", async () => {
  for (const [name, state] of Object.entries(STORED)) {
    const schedule = { ...loop, ...state } as ChatSchedule;
    server = [schedule];
    await React.act(() => refreshSchedules("local"));
    const { container, unmount } = await mount(<ScheduleCard call={call({ schedule })} />);
    await click(button(container, "Edit"));
    // A time in the past shows its problem in place of its words, and Save stays off.
    if (!button(container, "Save schedule")!.disabled) {
      assert.equal(heading(container), repeatText(schedule), name);
      await click(button(container, "Save schedule"));
      assert.ok(button(container, "Edit"), `${name}: the editor closes`);
    } else assert.equal(name, "one time that ran");
    assert.deepEqual(sent, [], name);
    await unmount();
  }
});

void test("a loop changes only when the user picks a new repeat", async () => {
  const { container, unmount } = await mount(<ScheduleCard call={call({ schedule: loop })} />);
  await click(button(container, "Edit"));
  assert.ok(!container.querySelector("[id$='-time']"), "no time that is not the loop's");
  await pickRepeat(container, "Daily");
  await click(button(container, "Cancel"));
  await click(button(container, "Edit"));
  assert.equal(heading(container), "Every 10 minutes", "Cancel forgets the pick");
  await pickRepeat(container, "Custom");
  assert.notEqual(heading(container), "Every 10 minutes");
  assert.ok(container.querySelector("[id$='-every']"));
  await click(button(container, "Save schedule"));
  assert.equal(sent.length, 1);
  await unmount();
});

void test("Save is off while the picked times are not valid", async () => {
  const past = { ...loop, ...STORED["one time that ran"] } as ChatSchedule;
  server = [past];
  await refreshSchedules("local");
  const { container, unmount } = await mount(<ScheduleCard call={call({ schedule: past })} />);
  await click(button(container, "Edit"));
  assert.equal(button(container, "Save schedule")?.disabled, true);
  await click(button(container, "Next month"));
  await click(button(container, "Next month"));
  const day = [...container.querySelectorAll<HTMLButtonElement>("button")].find(
    (b) => b.textContent?.trim() === "15" && !b.disabled,
  );
  await click(day);
  assert.equal(button(container, "Save schedule")?.disabled, false);
  await unmount();
});

void test("a halted one-time run shows its own time, never when it was made", async () => {
  const halted = { ...loop, ...STORED["one time that waits for Resume"] } as ChatSchedule;
  // An earlier run at another time does not count: the user set a new time after it.
  const again = { ...halted, last_run_at: "2026-12-23T10:00:00Z" };
  const set = repeatText({ ...halted, next_at: halted.run_at });
  assert.match(set, /2099/);
  assert.equal(repeatText(halted), set);
  assert.equal(repeatText(again), set);
  // An older server does not send the time.
  assert.equal(repeatText({ ...halted, run_at: undefined }), msg("chat_schedule.once"));
});

void test("a finished one-time run says Completed and when it was", async () => {
  const text = await cardText({
    ...loop,
    ...STORED["one time that ran"],
    // Run now came later; it is not the time of the schedule.
    last_run_at: "2026-12-24T17:00:00Z",
    runs: [
      { at: "2026-12-24T17:00:00Z", by_hand: true, outcome: "ok", error: null },
      { at: "2026-12-23T10:00:00Z", by_hand: false, outcome: "ok", error: null },
    ],
  } as ChatSchedule);
  assert.match(text, /Completed/);
  assert.match(text, /Once on Dec 23, 2026 at 10:00/);
  assert.doesNotMatch(text, /Ended|Done\./);
});

void test("each change says that it worked, as for a scheduled optimization", async () => {
  const { shown, restore } = toasts();
  const { container, unmount } = await mount(<ScheduleCard call={call({ schedule: loop })} />);
  try {
    await click(button(container, "Run now"));
    await click(toggle(container));
    await click(toggle(container));
    await click(button(container, "Edit"));
    await pickRepeat(container, "Daily");
    await click(button(container, "Save schedule"));
    await click(button(container, "Delete schedule"));
    assert.match(container.textContent ?? "", /The list of runs is deleted too. The chats stay./);
    await click(button(container, "Delete now"));
    assert.deepEqual(shown, [
      "The run starts soon.",
      "The scheduled run is paused.",
      "The scheduled run is on again.",
      "The schedule is saved.",
      "The schedule is deleted.",
    ]);
  } finally {
    restore();
    await unmount();
  }
});

void test("Run now sits beside the switch, as for a scheduled optimization", async () => {
  const { container, unmount } = await mount(<ScheduleCard call={call({ schedule: loop })} />);
  assert.ok(toggle(container)?.parentElement?.contains(button(container, "Run now")!));
  await unmount();
});

void test("Arabic and Hebrew have their own forms for two, few and many", () => {
  const text = (locale: "ar" | "he", unit: string, count: number) =>
    formatTemplate(
      (buildActiveCatalog(locale) as Record<string, string>)[`chat_schedule.every_${unit}`]!,
      { count },
      locale,
    ).replace(/[\u2066-\u2069]/g, "");
  assert.equal(text("ar", "minutes", 2), "كل دقيقتين");
  assert.equal(text("ar", "minutes", 3), "كل 3 دقائق");
  assert.equal(text("ar", "minutes", 11), "كل 11 دقيقة");
  assert.equal(text("ar", "days", 11), "كل 11 يومًا");
  // Hebrew has a dual word, so the number itself does not show.
  for (const unit of ["minutes", "hours", "days"]) {
    assert.doesNotMatch(text("he", unit, 2), /2/);
    assert.match(text("he", unit, 3), /3/);
  }
});

void test("five cards that mount together share their reads", async () => {
  const { unmount } = await mount(
    [1, 2, 3, 4, 5].map((n) => <ScheduleCard key={n} call={call({ schedule: loop })} />),
  );
  assert.ok(reads >= 1 && reads <= 2, `${reads} reads`);
  await unmount();
});

void test("a read from before a change does not undo it", async () => {
  const { container, unmount } = await mount(strip());
  const release = closeGate();
  const old = refreshSchedules("local");
  await tick();
  await click(toggle(container));
  await React.act(async () => {
    release();
    await old;
  });
  assert.equal(isOn(container), "false");
  await unmount();
});

void test("the end of a turn reads the schedules again", async () => {
  const { show, unmount } = await mount(strip(true));
  reads = 0;
  await show(strip(false));
  assert.equal(reads, 1);
  await unmount();
});

void test("the page reads again every 10 seconds while a schedule is active", async () => {
  const original = globalThis.setTimeout;
  const polls: Array<() => void> = [];
  globalThis.setTimeout = ((fn: () => void, ms?: number) => {
    if (ms !== 10_000) return original(fn, ms);
    polls.push(fn);
    return original(() => {}, 0);
  }) as unknown as typeof setTimeout;
  const { unmount } = await mount(strip());
  try {
    reads = 0;
    assert.ok(polls.length > 0);
    await React.act(async () => polls.at(-1)!());
    await tick();
    assert.equal(reads, 1);
  } finally {
    globalThis.setTimeout = original;
    await unmount();
  }
});

void test("the strip says that a schedule needs the user, and why", async () => {
  server = [{ ...loop, status: "paused", reason: "no_access", needs_user: true } as ChatSchedule];
  await refreshSchedules("local");
  const { container, unmount } = await mount(strip());
  const reason = buildActiveCatalog("en")["chat_schedule.reason.no_access"]!;
  assert.ok(container.textContent?.includes(`Needs you · ${reason}`), container.textContent ?? "");
  await unmount();
});

void test("the list holds the schedules of all chats", async () => {
  server = [loop, { ...loop, id: "s2", conversation_id: "c2", title: "Else" }];
  await refreshSchedules("local");
  const { container, unmount } = await mount(strip());
  await click(button(container, buildActiveCatalog("en")["chat_schedule.all"]!));
  const dialog = document.querySelector("[role=dialog]");
  assert.ok(dialog?.textContent?.includes("Build check"));
  assert.ok(dialog?.textContent?.includes("Else"));
  await unmount();
});
