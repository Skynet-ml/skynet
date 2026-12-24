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
const { ChatSourceContext } = await import("./JobSummaryCard");
const { browserTimeZone } = await import("@/shared/lib/schedule-rule");
const { toast } = await import("react-toastify");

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
/** A read takes the rows of now and answers after this. */
let gate: Promise<void> | null = null;
let refuse = 0;
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const { pathname } = new URL(String(input), "https://example.test");
  const method = init?.method ?? "GET";
  if (method === "GET") {
    reads += 1;
    const answer = Response.json(server);
    await gate;
    return answer;
  }
  sent.push({ method, path: pathname, body: init?.body ? JSON.parse(String(init.body)) : null });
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

const call = (result: unknown): AgentToolCall =>
  ({
    id: "t1",
    tool: "create_schedule",
    status: "done",
    payload: { arguments: { title: "Build check" }, result },
  }) as unknown as AgentToolCall;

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
  assert.equal(toggle(container), undefined);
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

void test("a turn that a schedule started is labelled and is not the user's message", async () => {
  const { container, unmount } = await mount(
    <UserBubble content="Check the build" scheduled={{ title: "Build check" }} editable />,
  );
  assert.ok(container.textContent?.includes("Scheduled: Build check"));
  assert.equal(button(container, "Edit"), undefined);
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
  await click(button(container, "Save schedule"));
  assert.deepEqual(sent, [
    {
      method: "PUT",
      path: "/chat-schedules/s1/schedule",
      body: { ...daily.rule, timezone: "Asia/Tokyo" },
    },
  ]);
  assert.ok(button(container, "Edit"), "the editor closes after the answer");
  await unmount();
});

void test("a refused time stays open in the editor", async () => {
  const original = toast.error;
  toast.error = (() => 0) as unknown as typeof toast.error;
  const { container, unmount } = await mount(<ScheduleCard call={call({ schedule: loop })} />);
  try {
    await click(button(container, "Edit"));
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
    assert.equal(button(container, "Edit"), undefined, JSON.stringify(state));
    await unmount();
  }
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

void test("a finished one-time run takes a new time, and nothing but one", async () => {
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
  assert.equal(container.querySelector("[role=combobox][aria-label='Schedule']"), null);
  await click(button(container, "Save schedule"));
  assert.equal(sent[0]?.path, "/chat-schedules/s1/schedule");
  const body = sent[0]?.body as { frequency: string; extra: string[] };
  assert.equal(body.frequency, "once");
  assert.deepEqual(body.extra, ["2099-01-02T10:00"]);
  await unmount();
});

void test("a one-time run shows its time in plain sight", async () => {
  const once = { ...loop, kind: "once", interval_seconds: null } as ChatSchedule;
  server = [once];
  await refreshSchedules("local");
  const { container, unmount } = await mount(<ScheduleCard call={call({ schedule: once })} />);
  assert.match(container.textContent ?? "", /Next run: /);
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
