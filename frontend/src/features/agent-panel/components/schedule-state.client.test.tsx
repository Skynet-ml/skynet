/*
 * What a schedule shows, state by state, against what the server allows then.
 * One table for the chat card, the chat's strip and the Scheduled run tab.
 * schedule-state.render.test.ts runs this file through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { ContinuousCycle, ContinuousPlan, ScheduleRule } from "@/shared/types/continuous";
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
const { refreshSchedules } = await import("../lib/chat-schedules-api");
const { ContinuousTab } = await import("@/features/optimizations/components/ContinuousTab");
const { msg } = await import("@/shared/lib/messages");
const { scheduleShows } = await import("@/shared/lib/schedule-state");

let chat: ChatSchedule[] = [];
let plan: ContinuousPlan | null = null;
globalThis.fetch = (async (input: RequestInfo | URL) =>
  Response.json(
    String(input).includes("chat-schedules") ? chat : { plan, eligible: true },
  )) as typeof fetch;
after(() => dom.window.close());

const rule: ScheduleRule = {
  frequency: "daily",
  every: 1,
  time: "09:00",
  weekdays: [0],
  month_day: 1,
  timezone: "UTC",
};
const PAST = "2020-01-02T09:00:00Z";
const LATER = "2099-01-02T09:00:00Z";

/** The words that can stand under the state. The card may show only those that the row names. */
const NOTES = [
  "chat_schedule.reason.user",
  "chat_schedule.reason.busy",
  "chat_schedule.reason.usage_limit",
  "chat_schedule.reason.hour_limit",
  "chat_schedule.reason.archived",
  "chat_schedule.reason.no_access",
  "chat_schedule.reason.balance",
  "chat_schedule.reason.failed",
  "chat_schedule.reason.stopped",
  "chat_schedule.reason.expired",
  "chat_schedule.reason.shared",
  "chat_schedule.error.other",
  "chat_schedule.run_waits",
  "continuous_tab.paused.user",
  "continuous_tab.paused.allowance",
  "continuous_tab.paused.funds",
  "continuous_tab.paused.failing",
  "schedule.ended.missed",
  "schedule.ended.allowance",
  "schedule.ended.balance",
  "schedule.ended.usage_limit",
] as const;
type Note = (typeof NOTES)[number];

async function shown(node: React.ReactNode) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => root.render(<TooltipProvider>{node}</TooltipProvider>));
  await React.act(() => new Promise((r) => setTimeout(r, 10)));
  const has = (label: string) =>
    [...container.querySelectorAll<HTMLButtonElement>("button")].some(
      (b) => (b.getAttribute("aria-label") ?? b.textContent) === label && !b.disabled,
    );
  const toggle = container.querySelector("[role=switch]")?.getAttribute("aria-checked");
  const actions = [
    toggle === "true" && "pause",
    toggle === "false" && "resume",
    has("Stop") && "stop",
    has("Run now") && "run",
    has("Edit") && "edit",
  ].filter(Boolean);
  const text = container.textContent ?? "";
  await React.act(async () => root.unmount());
  container.remove();
  return {
    actions: actions.join(" "),
    notes: NOTES.filter((key) => text.includes(msg(key))),
    text,
  };
}

const CHAT: Record<ChatSchedule["kind"], Partial<ChatSchedule>> = {
  interval: { interval_seconds: 600, ends_at: LATER },
  self_paced: { ends_at: LATER },
  calendar: { rule },
  once: { run_at: LATER },
};
type Kind = keyof typeof CHAT;
const LOOPS: Kind[] = ["interval", "self_paced"];
const REPEATING: Kind[] = [...LOOPS, "calendar"];
const ALL: Kind[] = [...REPEATING, "once"];

/** Edit is a rule of the kind: a loop that sets its own times has none, an ended repeat neither. */
const edits = (kind: Kind, ended: boolean) => kind === "once" || (kind !== "self_paced" && !ended);

const active = { status: "active", next_at: LATER } as const;
const user = { status: "paused", reason: "user" } as const;
const stopped = { status: "ended", reason: "stopped" } as const;
/** State, kinds, the label, what the server allows besides Edit, the notes. */
const CHAT_ROWS: Array<[Partial<ChatSchedule>, Kind[], string, string, Note[]]> = [
  [active, ALL, "Active", "pause run", []],
  // Its last run comes after the last day.
  [{ ...active, ends_at: PAST }, LOOPS, "Active", "pause run", []],
  [{ ...active, reason: "busy" }, ALL, "Active", "pause run", ["chat_schedule.reason.busy"]],
  ...(["hour_limit", "usage_limit", "balance"] as const).map(
    (reason): (typeof CHAT_ROWS)[number] => [
      { ...active, reason },
      ALL,
      "Active",
      "pause run",
      [`chat_schedule.reason.${reason}`],
    ],
  ),
  [{ ...active, run_waits: true }, ALL, "Active", "pause", ["chat_schedule.run_waits"]],
  [{ ...active, running: true }, ALL, "Running now", "stop", []],
  [{ ...active, reason: "busy", running: true }, ALL, "Running now", "stop", []],
  [user, ALL, "Paused", "resume run", ["chat_schedule.reason.user"]],
  [
    { ...user, run_waits: true },
    ALL,
    "Paused",
    "resume",
    ["chat_schedule.reason.user", "chat_schedule.run_waits"],
  ],
  [{ ...user, running: true }, ALL, "Running now", "stop", []],
  ...(["shared", "archived", "no_access"] as const).map((reason): (typeof CHAT_ROWS)[number] => [
    { status: "paused", reason },
    ALL,
    "Paused",
    "resume run",
    [`chat_schedule.reason.${reason}`],
  ]),
  [{ ...user, ends_at: PAST }, LOOPS, "Ended", "run", ["chat_schedule.reason.expired"]],
  [{ ...user, ends_at: PAST, running: true }, LOOPS, "Running now", "stop", []],
  [stopped, ALL, "Ended", "resume run", ["chat_schedule.reason.stopped"]],
  [{ ...stopped, ends_at: PAST }, LOOPS, "Ended", "run", ["chat_schedule.reason.expired"]],
  [
    { status: "ended", reason: "expired", ends_at: PAST },
    LOOPS,
    "Ended",
    "run",
    ["chat_schedule.reason.expired"],
  ],
  [
    { status: "ended", reason: "missed" },
    ["once"],
    "Ended",
    "resume run",
    ["schedule.ended.missed"],
  ],
  [{ status: "ended", reason: "missed", running: true }, ["once"], "Running now", "stop", []],
  [
    { status: "ended", reason: "balance" },
    ["once"],
    "Ended",
    "resume run",
    ["schedule.ended.balance"],
  ],
  [
    { status: "ended", reason: "usage_limit" },
    ["once"],
    "Ended",
    "resume run",
    ["schedule.ended.usage_limit"],
  ],
  [
    { status: "ended", reason: "failed", last_error: "boom" },
    ["once"],
    "Ended",
    "resume run",
    ["chat_schedule.reason.failed", "chat_schedule.error.other"],
  ],
  [
    { status: "ended", reason: "failed", last_error: "boom", running: true },
    ["once"],
    "Running now",
    "stop",
    [],
  ],
  [{ status: "ended", reason: "done" }, ALL, "Completed", "run", []],
  [{ status: "ended", reason: "done", running: true }, ALL, "Running now", "stop", []],
];

for (const [state, kinds, label, allowed, notes] of CHAT_ROWS) {
  for (const kind of kinds) {
    void test(`chat, ${kind}: ${JSON.stringify(state)}`, async () => {
      const schedule = {
        id: "s1",
        conversation_id: "c1",
        title: "Build check",
        prompt: "Check the build",
        kind,
        target: "chat",
        interval_seconds: null,
        rule: null,
        timezone: "UTC",
        reason: null,
        running: false,
        next_at: null,
        last_run_at: null,
        last_conversation_id: null,
        run_count: 2,
        run_waits: false,
        ends_at: null,
        total_cents: 12,
        last_error: null,
        needs_user: false,
        trust_mode: "supervised",
        created_at: "2019-12-01T09:00:00Z",
        runs: [],
        ...CHAT[kind],
        ...state,
      } as ChatSchedule;
      chat = [schedule];
      await refreshSchedules("local");
      const call = {
        id: "t1",
        tool: "create_schedule",
        status: "done",
        payload: { arguments: { title: "Build check" }, result: { schedule } },
      } as unknown as AgentToolCall;
      const card = await shown(<ScheduleCard call={call} />);
      const edit = edits(kind, state.status === "ended") ? " edit" : "";
      assert.equal(card.actions, allowed + edit);
      assert.deepEqual(card.notes, notes);
      assert.ok(card.text.includes(label), `${label} in: ${card.text}`);

      if (state.status === "ended" && !state.running) return;
      const strip = await shown(
        <ScheduleStrip conversationId="c1" streaming={false} onOpenChat={() => {}} />,
      );
      assert.equal(strip.actions, allowed.replace(/ ?run$/, ""));
      // The strip has one line, so it leaves out that a run waits.
      assert.deepEqual(
        strip.notes,
        notes.filter((key) => key !== "chat_schedule.run_waits"),
      );
    });
  }
}

void test("the shared answer is right also where a card hides the control anyway", () => {
  const facts = { status: "active", reason: null, running: false, waits: false } as const;
  assert.equal(scheduleShows({ ...facts, kind: "self_paced" }).edit, false);
  assert.equal(scheduleShows({ ...facts, kind: "interval" }).edit, true);
  const waiting = scheduleShows({ ...facts, kind: "optimization", status: "waiting" });
  assert.deepEqual([waiting.runNow, waiting.toggle, waiting.edit], [false, null, false]);
});

type Reason = ContinuousPlan["pause_reason"];
type Cycle = ContinuousCycle["status"];
/** Status, reason, the open check, the label, what the server allows, the notes. */
const PLAN_ROWS: Array<[ContinuousPlan["status"], Reason, Cycle | null, string, string, Note[]]> = [
  ["waiting", null, null, "Waiting", "", []],
  ...(["failed", "cancelled", "stopped", "missing", "no_test_split"] as const).map(
    (why): (typeof PLAN_ROWS)[number] => ["ended", why, null, "Did not start", "", []],
  ),
  ["active", null, null, "Active", "pause run edit", []],
  ["active", null, "awaiting_review", "Active", "pause edit", []],
  ["paused", "user", "awaiting_review", "Paused", "resume edit", ["continuous_tab.paused.user"]],
  ["ended", "missed", "awaiting_review", "Ended", "resume edit", ["schedule.ended.missed"]],
  ["ended", "completed", "awaiting_review", "Completed", "edit", []],
  ...(["checking", "optimizing"] as const).flatMap((cycle): typeof PLAN_ROWS => [
    ["active", null, cycle, "Running now", "pause edit", []],
    ["paused", "user", cycle, "Running now", "resume edit", []],
    ["paused", "funds", cycle, "Running now", "resume edit", []],
    ["ended", "missed", cycle, "Running now", "resume edit", []],
    ["ended", "check_failed", cycle, "Running now", "resume edit", []],
    ["ended", "allowance", cycle, "Running now", "resume edit", []],
    ["ended", "funds", cycle, "Running now", "resume edit", []],
    ["ended", "completed", cycle, "Running now", "edit", []],
  ]),
  ["paused", "user", null, "Paused", "resume run edit", ["continuous_tab.paused.user"]],
  ["paused", "allowance", null, "Paused", "resume run edit", ["continuous_tab.paused.allowance"]],
  ["paused", "funds", null, "Paused", "resume run edit", ["continuous_tab.paused.funds"]],
  ["paused", "failing", null, "Paused", "resume run edit", ["continuous_tab.paused.failing"]],
  ["ended", "missed", null, "Ended", "resume run edit", ["schedule.ended.missed"]],
  ["ended", "check_failed", null, "Ended", "resume run edit", ["chat_schedule.reason.failed"]],
  ["ended", "allowance", null, "Ended", "resume run edit", ["schedule.ended.allowance"]],
  ["ended", "funds", null, "Ended", "resume run edit", ["schedule.ended.balance"]],
  ["ended", "completed", null, "Completed", "run edit", []],
];

for (const [status, why, cycle, label, allowed, notes] of PLAN_ROWS) {
  void test(`optimization: ${status}, ${why}, ${cycle}`, async () => {
    plan = {
      id: "p1",
      source_optimization_id: "run",
      incumbent_optimization_id: "run",
      status,
      pause_reason: why,
      schedule: rule,
      next_check_at: status === "active" ? LATER : null,
      upcoming_checks: [],
      permitted: { task_model: false, reflection_model: false },
      cycle_budget_cents: 500,
      usage: { month: "2026-12", limit_cents: null, committed_cents: 0, resets_at: LATER },
      cycles: cycle
        ? [
            {
              id: "c1",
              slot: PAST,
              month: "2026-12",
              status: cycle,
              changes: [],
              detail_code: null,
              detail_params: {},
              snapshot: null,
              optimization_id: null,
              incumbent_score: null,
              candidate_score: null,
              spent_cents: null,
              created_at: PAST,
            },
          ]
        : [],
    };
    const tab = await shown(<ContinuousTab optimizationId="run" />);
    assert.equal(tab.actions, allowed);
    assert.deepEqual(tab.notes, notes);
    assert.ok(tab.text.includes(label), `${label} in: ${tab.text}`);
  });
}
