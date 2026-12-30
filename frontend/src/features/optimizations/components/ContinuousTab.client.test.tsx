/*
 * Mounts the Scheduled run tab in jsdom. ContinuousTab.render.test.ts runs this
 * file through jiti inside `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, beforeEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { ContinuousCycle, ContinuousPlan } from "@/shared/types/continuous";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
dom.window.HTMLElement.prototype.scrollIntoView = () => {};
const observers: Array<{ seen: Element[]; notify: () => void }> = [];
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
    seen: Element[] = [];
    notify: () => void;
    constructor(notify: () => void) {
      this.notify = notify;
      observers.push(this);
    }
    observe(element: Element) {
      this.seen.push(element);
    }
    unobserve() {}
    disconnect() {
      this.seen = [];
    }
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
const { toast } = await import("react-toastify");
const { describeSchedule } = await import("@/shared/ui/schedule/schedule-editor");
const { ContinuousTab } = await import("./ContinuousTab");

const plan: ContinuousPlan = {
  id: "p1",
  source_optimization_id: "run",
  incumbent_optimization_id: "run",
  status: "active",
  pause_reason: null,
  schedule: {
    frequency: "daily",
    every: 1,
    time: "09:00",
    weekdays: [0],
    month_day: 1,
    timezone: "UTC",
  },
  next_check_at: "2099-01-02T09:00:00Z",
  upcoming_checks: ["2099-01-02T09:00:00Z"],
  permitted: { task_model: false, reflection_model: false },
  cycle_budget_cents: 500,
  usage: {
    month: "2026-12",
    limit_cents: null,
    committed_cents: 0,
    resets_at: "2027-01-01T00:00:00Z",
  },
  cycles: [],
};
const cycle: ContinuousCycle = {
  id: "c1",
  slot: "2026-12-23T09:00:00Z",
  month: "2026-12",
  status: "checking",
  changes: [],
  detail_code: null,
  detail_params: {},
  snapshot: null,
  optimization_id: null,
  incumbent_score: null,
  candidate_score: null,
  spent_cents: null,
  created_at: "2026-12-23T09:00:00Z",
};

let server: ContinuousPlan | null = plan;
let unreadable = false;
let gate: Promise<void> | null = null;
let sent: string[] = [];
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const { pathname } = new URL(String(input), "https://example.test");
  const method = init?.method ?? "GET";
  if (method === "GET") {
    await gate;
    if (unreadable) return Response.json({ detail: "Down" }, { status: 500 });
    return Response.json({ plan: server, eligible: true });
  }
  sent.push(`${method} ${pathname}`);
  if (method === "DELETE") {
    server = null;
    return new Response(null, { status: 204 });
  }
  return Response.json(server);
}) as typeof fetch;

beforeEach(() => {
  server = plan;
  sent = [];
  unreadable = false;
});
after(() => dom.window.close());

const tick = () => React.act(() => new Promise((r) => setTimeout(r, 30)));

async function open(shown: ContinuousPlan) {
  server = shown;
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const show = async (optimizationId: string) => {
    await React.act(async () =>
      root.render(
        <TooltipProvider>
          <ContinuousTab optimizationId={optimizationId} />
        </TooltipProvider>,
      ),
    );
    await tick();
  };
  await show("run");
  return { container, show, unmount: () => React.act(async () => root.unmount()) };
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

void test("the bones take the shape that the tab last had", async () => {
  const load = async () => {
    let release = () => {};
    gate = new Promise((resolve) => (release = resolve));
    const { container, unmount } = await open(plan);
    const bones = container.querySelector("[role=status]")?.textContent ?? "";
    assert.ok(!container.querySelector("button"), "nothing to press in the bones");
    gate = null;
    release();
    await tick();
    assert.ok(button(container, "Run now"));
    await unmount();
    return bones;
  };
  // This test is the first one: nothing is remembered about the run yet.
  assert.doesNotMatch(await load(), /Check history/);
  assert.match(await load(), /Check history/);
});

void test("Run now checks the plan once, also while it is paused", async () => {
  for (const status of ["active", "paused"] as const) {
    sent = [];
    const { container, unmount } = await open({
      ...plan,
      status,
      pause_reason: status === "paused" ? "user" : null,
    });
    await React.act(async () => button(container, "Run now")!.click());
    await tick();
    assert.deepEqual(sent, ["POST /continuous/p1/run"]);
    assert.ok(container.querySelector("[role=switch]"));
    await unmount();
  }
});

void test("Run now waits while a check, its run or its review is open", async () => {
  for (const status of ["checking", "optimizing", "awaiting_review"] as const) {
    const { container, unmount } = await open({ ...plan, cycles: [{ ...cycle, status }] });
    assert.equal(button(container, "Run now")?.disabled, true, status);
    await unmount();
  }
  const { container, unmount } = await open({ ...plan, cycles: [{ ...cycle, status: "failed" }] });
  assert.equal(button(container, "Run now")?.disabled, false);
  await unmount();
});

void test("a finished one-time plan says Completed and can take a new time or run again", async () => {
  const { container, unmount } = await open({
    ...plan,
    status: "ended",
    pause_reason: "completed",
    schedule: { ...plan.schedule, frequency: "once", extra: ["2026-12-23T09:00"] },
    next_check_at: null,
    upcoming_checks: [],
  });
  assert.match(container.textContent ?? "", /Completed/);
  assert.doesNotMatch(container.textContent ?? "", /Did not start/);
  assert.ok(!container.querySelector("[role=switch]"));
  assert.ok(button(container, "Run now"));
  assert.ok(button(container, "Edit"));
  await unmount();
});

void test("a one-time plan that missed its time says Ended and can take a new one", async () => {
  const { container, unmount } = await open({
    ...plan,
    status: "ended",
    pause_reason: "missed",
    schedule: { ...plan.schedule, frequency: "once", extra: ["2026-12-01T09:00"] },
    next_check_at: null,
    upcoming_checks: [],
  });
  assert.match(container.textContent ?? "", /Ended/);
  assert.doesNotMatch(container.textContent ?? "", /Completed|Did not start/);
  assert.match(container.textContent ?? "", /It missed its time\. Resume it to run soon\./);
  assert.ok(button(container, "Run now"));
  assert.ok(button(container, "Edit"));
  await unmount();
});

void test("a one-time plan without a result says why, and the switch resumes it", async () => {
  const reasons = {
    check_failed: /The run failed\./,
    allowance: /The monthly limit is spent\. Resume it next month\./,
    funds: /The balance is too low\. Add funds, then resume it\./,
  } as const;
  for (const [reason, words] of Object.entries(reasons)) {
    sent = [];
    const { container, unmount } = await open({
      ...plan,
      status: "ended",
      pause_reason: reason as keyof typeof reasons,
      schedule: { ...plan.schedule, frequency: "once", extra: ["2026-12-23T09:00"] },
      next_check_at: null,
      upcoming_checks: [],
    });
    const text = container.textContent ?? "";
    assert.match(text, /Ended/);
    assert.match(text, words);
    assert.doesNotMatch(text, /Did not start/);
    assert.ok(button(container, "Edit"));
    const toggle = container.querySelector<HTMLElement>("[role=switch]")!;
    assert.equal(toggle.getAttribute("aria-checked"), "false");
    await click(toggle);
    assert.deepEqual(sent, ["POST /continuous/p1/resume"], reason);
    await unmount();
  }
});

void test("a one-time plan says Running now until its run has a result", async () => {
  const { container, unmount } = await open({
    ...plan,
    schedule: { ...plan.schedule, frequency: "once", extra: ["2026-12-23T09:00"] },
    next_check_at: null,
    upcoming_checks: [],
    cycles: [cycle],
  });
  assert.match(container.textContent ?? "", /Running now/);
  assert.ok(button(container, "Edit"));
  await unmount();
});

void test("a plan whose first run failed still says that it did not start", async () => {
  const { container, unmount } = await open({
    ...plan,
    status: "ended",
    pause_reason: "failed",
    next_check_at: null,
    upcoming_checks: [],
  });
  assert.match(container.textContent ?? "", /Did not start/);
  assert.ok(!button(container, "Run now"));
  await unmount();
});

const DELETABLE: Record<string, Partial<ContinuousPlan>> = {
  active: {},
  paused: { status: "paused", pause_reason: "user" },
  completed: { status: "ended", pause_reason: "completed", next_check_at: null },
  "not started": { status: "ended", pause_reason: "failed", next_check_at: null },
  waiting: { status: "waiting", next_check_at: null },
  "a check goes on": { cycles: [cycle] },
  "a run goes on": { cycles: [{ ...cycle, status: "optimizing" }] },
};

void test("Delete asks first in every state, says what goes away, and then the tab is off", async () => {
  const shown: unknown[] = [];
  const { success } = toast;
  toast.success = ((text: unknown) => shown.push(text)) as unknown as typeof toast.success;
  try {
    for (const [name, state] of Object.entries(DELETABLE)) {
      sent = [];
      shown.length = 0;
      const { container, unmount } = await open({ ...plan, ...state });
      await click(button(container, "Delete schedule"));
      assert.deepEqual(sent, [], name);
      assert.match(container.textContent ?? "", /The check history is deleted too. The runs stay./);
      await click(button(container, "Delete now"));
      assert.deepEqual(sent, ["DELETE /continuous/p1"], name);
      assert.deepEqual(shown, ["The schedule is deleted."], name);
      assert.equal(
        container.querySelector("[role=switch]")?.getAttribute("aria-checked"),
        "false",
        name,
      );
      assert.ok(!button(container, "Run now"), name);
      await unmount();
    }
  } finally {
    toast.success = success;
  }
});

void test("a plan that did not load can be tried again, and another run starts afresh", async () => {
  unreadable = true;
  const { container, show, unmount } = await open(plan);
  assert.match(container.querySelector("[role=alert]")?.textContent ?? "", /could not load/);
  unreadable = false;
  await click(button(container, "Try again"));
  assert.ok(!container.querySelector("[role=alert]"));
  assert.ok(button(container, "Run now"));

  unreadable = true;
  await show("second");
  assert.ok(container.querySelector("[role=alert]"), "the plan of the first run is gone");
  unreadable = false;
  await show("third");
  assert.ok(button(container, "Run now"), "the error of the second run is gone");
  await unmount();
});

const STORED: Record<string, Partial<ContinuousPlan["schedule"]>> = {
  "every day": {},
  "every hour": { frequency: "hourly" },
  "every 5 hours": { frequency: "hourly", every: 5 },
  "every second week on two days": { frequency: "weekly", every: 2, weekdays: [1, 4] },
  "the 31st of the month": { frequency: "monthly", month_day: 31 },
  "an older plan with checks under one hour apart": {
    extra: ["2099-01-02T10:00", "2099-01-02T10:20"],
  },
  "a left-out day in another zone": { skip: ["2099-01-03T09:00"], timezone: "Asia/Tokyo" },
  "one time": { frequency: "once", extra: ["2099-01-02T10:00"] },
};

void test("the editor shows the stored rule, and Save without a change sends nothing", async () => {
  for (const [name, rule] of Object.entries(STORED)) {
    const schedule = { ...plan.schedule, ...rule };
    const { container, unmount } = await open({ ...plan, schedule });
    await click(button(container, "Edit"));
    assert.equal(
      container.querySelector("[aria-live=polite]")?.textContent,
      describeSchedule(schedule),
      name,
    );
    await click(button(container, "Save schedule"));
    assert.deepEqual(sent, [], name);
    assert.ok(button(container, "Edit"), name);
    await unmount();
  }
});

/** Lay out the repeats with the given widths; `resize` changes one as the browser would. */
async function withWidths(
  body: (widths: { room: number; names: number }, resize: (names?: boolean) => Promise<void>) => Promise<void>,
) {
  const proto = dom.window.HTMLElement.prototype;
  const widths = { room: 0, names: 600 };
  Object.defineProperty(proto, "offsetWidth", {
    configurable: true,
    get(this: HTMLElement) {
      return this.hasAttribute("data-preset-probe") ? widths.names : 0;
    },
  });
  Object.defineProperty(proto, "clientWidth", { configurable: true, get: () => widths.room });
  const resize = (names = false) =>
    React.act(async () => {
      for (const { seen, notify } of observers) {
        const hit = seen.some((element) =>
          names
            ? element.hasAttribute("data-preset-probe")
            : element.querySelector(":scope > [data-preset-probe]"),
        );
        if (hit) notify();
      }
    });
  try {
    await body(widths, resize);
  } finally {
    delete (proto as { offsetWidth?: number }).offsetWidth;
    delete (proto as { clientWidth?: number }).clientWidth;
  }
}

const dropdown = (root: ParentNode) =>
  root.querySelector<HTMLElement>("[role=combobox][aria-label='Check schedule']");
const picked = (root: ParentNode) =>
  root.querySelector<HTMLElement>("[aria-label='Check schedule'] [role=radio][aria-checked=true]");

void test("the repeats are segments only while every name fits in full", async () => {
  await withWidths(async (widths, resize) => {
    widths.room = 599;
    const { container, unmount } = await open(plan);
    await click(button(container, "Edit"));
    const names = [...container.querySelectorAll("[data-preset-probe] > span")];
    assert.equal(names.length, 7);
    assert.equal(names[5]?.textContent, "Once");
    assert.ok(dropdown(container));
    widths.room = 600;
    await resize();
    assert.ok(!dropdown(container), "the room got wide enough");
    widths.names = 601;
    await resize(true);
    assert.ok(dropdown(container), "the names got too wide, as with another font");
    await click(button(container, "Cancel"));
    assert.ok(
      observers.every(({ seen }) => !seen.some((e) => e.hasAttribute("data-preset-probe"))),
      "a closed editor watches nothing",
    );
    await unmount();
  });
});

void test("the repeats keep the keyboard focus when they change their shape", async () => {
  await withWidths(async (widths, resize) => {
    widths.room = 600;
    const { container, unmount } = await open(plan);
    await click(button(container, "Edit"));
    const setRoom = async (room: number) => {
      widths.room = room;
      await resize();
    };
    const isFocused = (element: HTMLElement | null) =>
      element !== null && element === document.activeElement;
    await React.act(async () => picked(container)!.focus());
    await setRoom(500);
    assert.ok(isFocused(dropdown(container)), "segments to dropdown");
    await setRoom(600);
    assert.ok(isFocused(picked(container)), "dropdown to segments");
    await setRoom(500);
    await React.act(async () => {
      dropdown(container)!.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true }),
      );
    });
    assert.equal(dropdown(container)?.getAttribute("aria-expanded"), "true");
    await setRoom(600);
    await React.act(() => new Promise((done) => setTimeout(done, 10)));
    assert.ok(isFocused(picked(container)), "open dropdown to segments");
    const other = button(container, "Cancel")!;
    await React.act(async () => other.focus());
    await setRoom(500);
    assert.ok(isFocused(other), "the focus elsewhere stays");
    await unmount();
  });
});

void test("a window resize that closes the open repeats does not lose or steal the focus", async () => {
  await withWidths(async (widths, resize) => {
    widths.room = 500;
    const { container, unmount } = await open(plan);
    await click(button(container, "Edit"));
    const settle = () => React.act(() => new Promise((done) => setTimeout(done, 10)));
    const press = (element: Element, key: string) =>
      React.act(async () => {
        element.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key, bubbles: true }));
      });
    // A browser tells the window first, which closes the list, and the observers right after.
    // The list gives the focus back in a later task, so no step here may wait.
    const resizeWindow = async (room: number, between?: () => void) => {
      React.act(() => {
        dom.window.dispatchEvent(new dom.window.Event("resize"));
      });
      assert.ok(!container.querySelector("[aria-expanded=true]"), "the list is closed");
      if (between) React.act(between);
      widths.room = room;
      await resize();
      await settle();
    };
    const openList = async () => {
      await React.act(async () => dropdown(container)!.focus());
      await press(dropdown(container)!, "ArrowDown");
      assert.equal(dropdown(container)?.getAttribute("aria-expanded"), "true");
    };

    await openList();
    await resizeWindow(600);
    assert.ok(picked(container) === document.activeElement, "the segments get the focus");

    await resizeWindow(500);
    assert.ok(dropdown(container) === document.activeElement, "the dropdown gets the focus");

    const other = button(container, "Cancel")!;
    await openList();
    await resizeWindow(600, () => other.focus());
    assert.ok(other === document.activeElement, "another field keeps the focus");

    await resizeWindow(500);
    await openList();
    await press(document.activeElement!, "Escape");
    await settle();
    assert.ok(dropdown(container) === document.activeElement, "a closed list gives it back");
    await React.act(async () => dropdown(container)!.blur());
    await resizeWindow(600);
    assert.ok(document.body === document.activeElement, "no focus there, so none moves");
    await unmount();
  });
});
