/*
 * node --test cannot load .tsx, so this runs through jiti (plan-calibration.render.test.ts
 * spawns it inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, describe, it, mock } from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { JSDOM } from "jsdom";

import { setClientLocale } from "@/shared/lib/runtime-locale";
import { CALIBRATION_POLL_MS, type CalibrationState, type CliSessionChat } from "../lib/calibration";
import type { ScheduleRule } from "@/shared/types/continuous";

// Radix picks its layout effect when it loads, so the DOM must exist before the card imports.
const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(dom.window, { __APP_ENV__: { apiUrl: "https://api.example.test", localMode: true } });
Object.assign(globalThis, {
  // The classic JSX transform the test loader applies reads a global React.
  React,
  window: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  // The chat dialog's focus trap checks for inputs.
  HTMLInputElement: dom.window.HTMLInputElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  MutationObserver: dom.window.MutationObserver,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  FocusEvent: dom.window.FocusEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  MouseEvent: dom.window.MouseEvent,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
  // The CLI logo styles read matchMedia, customElements and style classes when they load.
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
  customElements: dom.window.customElements,
  HTMLStyleElement: dom.window.HTMLStyleElement,
  DocumentFragment: dom.window.DocumentFragment,
  ShadowRoot: dom.window.ShadowRoot,
  // Radix measures the open tooltip, and jsdom has no ResizeObserver.
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
const { createRoot } = await import("react-dom/client");
const { act } = React;
const { PlanCalibrationView } = await import("./PlanCalibrationCard");
// The schedule module loads Radix too, so it also waits for the DOM.
const { browserTimeZone, defaultRule } = await import("@/features/optimizations/schedule");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { CliChatView, CliSessionChatDialog } = await import("./CliSessionChat");
const { startCalibration, usePlanCalibration } = await import("../hooks/use-plan-calibration");

after(() => dom.window.close());

setClientLocale("en");

const idle: CalibrationState = {
  status: "idle",
  started_at: null,
  finished_at: null,
  schedule: null,
  next_run_at: null,
  rates: [],
  would_stop: [
    { kind: "skynet_run", label: "Tune the support bot", pid: null },
    { kind: "cli_process", label: "claude", pid: 4242 },
  ],
};

const done: CalibrationState = {
  ...idle,
  status: "done",
  started_at: "2026-11-20T10:00:00Z",
  finished_at: "2026-11-20T10:12:00Z",
  schedule: { frequency: "weekly", every: 1, time: "09:00", weekdays: [3], month_day: 1, timezone: "UTC" },
  next_run_at: "2026-11-27T10:00:00Z",
  rates: [
    { cli: "claude", limit: "weekly", model: "opus", percent_per_million_tokens: 0.35, measured_at: "2026-11-20T10:12:00Z" },
    { cli: "claude", limit: "model:sonnet", model: "sonnet", percent_per_million_tokens: 1.2, measured_at: "2026-11-20T10:12:00Z" },
  ],
  would_stop: [],
};

const actions = {
  onRefresh: () => Promise.resolve(idle),
  onStart: () => Promise.resolve("started" as const),
  onCancel: () => Promise.resolve(true),
  onSchedule: () => Promise.resolve(true),
};

const render = (state: CalibrationState | null, failed = false) =>
  renderToStaticMarkup(
    <TooltipProvider>
      <PlanCalibrationView state={state} failed={failed} {...actions} />
    </TooltipProvider>,
  );

void describe("PlanCalibrationView", () => {
  void it("before a start, lists what it stops, offers Start and the schedule, with no inline warning", () => {
    const html = render(idle);
    // The intro sits in the title's "i" tooltip, not under the title.
    assert.match(html, /aria-label="planCalibration\.about"/);
    assert.doesNotMatch(html, /<p[^>]*>planCalibration\.intro/);
    // The list has no heading, and a CLI process has its logo card with no kind label.
    assert.doesNotMatch(html, /planCalibration\.wouldStop\.title/);
    assert.match(html, /planCalibration\.kind\.run/);
    assert.match(html, /Tune the support bot/);
    assert.doesNotMatch(html, /planCalibration\.kind\.process/);
    assert.match(html, /role="img" aria-label="subscription\.cli\.claude"/);
    assert.doesNotMatch(html, /planCalibration\.warning/);
    assert.match(html, /planCalibration\.start</);
    assert.match(html, /planCalibration\.schedule\.off/);
    assert.match(html, /aria-label="planCalibration\.schedule\.about"/);
    assert.doesNotMatch(html, /planCalibration\.(running|cancel|status\.|schedule\.next)/);
  });

  void it("says so when nothing on this Mac uses the plans", () => {
    assert.match(render({ ...idle, would_stop: [] }), /planCalibration\.wouldStop\.none/);
  });

  void it("while it runs, shows progress, the blocked notice and Cancel, with no Start", () => {
    const html = render({ ...idle, status: "running", started_at: "2026-11-20T10:00:00Z" });
    assert.match(html, /planCalibration\.running/);
    assert.match(html, /planCalibration\.startedAt/);
    assert.match(html, /planCalibration\.blocked/);
    assert.match(html, /planCalibration\.cancel</);
    assert.doesNotMatch(html, /planCalibration\.(start<|wouldStop\.title)/);
  });

  void it("after a run, shows the result, the last run time, the rates, the schedule and its next run", () => {
    const html = render(done);
    assert.match(html, /planCalibration\.status\.done/);
    assert.match(html, /planCalibration\.lastRun/);
    assert.match(html, /planCalibration\.rate\.weekly/);
    assert.match(html, /planCalibration\.rate\.model/);
    assert.match(html, /continuous_tab\.schedule\.in_zone/);
    assert.match(html, /planCalibration\.schedule\.next/);
    assert.match(html, /planCalibration\.start</);
  });

  void it("shows a row for each plan, marks a plan with no rate, and says how long the run took", () => {
    const html = render(done);
    assert.match(html, /role="img" aria-label="subscription\.cli\.claude"/);
    assert.match(html, /role="img" aria-label="subscription\.cli\.codex"/);
    // Claude has two rates; Codex has none, so its row says it is not measured.
    assert.equal(html.match(/planCalibration\.provider\.none/g)?.length, 1);
    assert.match(html, /planCalibration\.took/);
    assert.doesNotMatch(html, /planCalibration\.elapsed/);
  });

  void it("says how long a running calibration has run", () => {
    const html = render({ ...idle, status: "running", started_at: "2026-11-20T10:00:00Z" });
    assert.match(html, /planCalibration\.elapsed/);
  });

  void it("after a restart stopped a run, shows when it started and no run length", () => {
    const html = render({ ...done, status: "failed", finished_at: null });
    assert.match(html, /planCalibration\.lastRun/);
    assert.doesNotMatch(html, /planCalibration\.took/);
  });

  void it("says an inconclusive run got no clear result", () => {
    const html = render({ ...done, status: "inconclusive", rates: [] });
    assert.match(html, /planCalibration\.status\.inconclusive/);
    assert.doesNotMatch(html, /planCalibration\.(status\.done|rate\.)/);
  });

  void it("after a cancel, still shows the old rates and when they were measured", () => {
    // A cancel leaves the backend idle with the rates of the last good run.
    const html = render({ ...idle, rates: done.rates });
    assert.match(html, /planCalibration\.rate\.weekly/);
    assert.match(html, /planCalibration\.rate\.model/);
    assert.match(html, /planCalibration\.measuredOn/);
    assert.doesNotMatch(html, /planCalibration\.status\./);
  });

  void it("shows an error row when the first load fails", () => {
    assert.match(render(null, true), /planCalibration\.loadFailed/);
  });
});

const withSession: CalibrationState = {
  ...idle,
  would_stop: [
    ...idle.would_stop,
    {
      kind: "cli_process",
      label: "codex",
      pid: 5151,
      session: {
        title: "Speed up the tests",
        message_count: 12,
        updated_at: "2026-11-20T09:00:00Z",
        path: "/Users/me/.codex/sessions/2026/11/20/rollout-1.jsonl",
      },
    },
  ],
};

const chat: CliSessionChat = {
  title: "Speed up the tests",
  message_count: 12,
  updated_at: "2026-11-20T09:00:00Z",
  path: "/Users/me/.codex/sessions/2026/11/20/rollout-1.jsonl",
  cli: "codex",
  total: 3,
  messages: [
    { role: "user", text: "Now run them in parallel", clipped: false },
    { role: "tool", id: "c1", name: "shell", input: "pytest -n 4", output: "12 passed", is_error: false, clipped: true },
    { role: "assistant", text: "Done: **12 passed**.", clipped: false },
  ],
};

void describe("PlanCalibrationView sessions", () => {
  void it("shows a CLI stop with a chat as a card with its CLI mark, title and an Open chat icon button", () => {
    const html = render(withSession);
    assert.match(html, /<bdi[^>]*>Speed up the tests<\/bdi>/);
    assert.match(html, /role="img" aria-label="subscription\.cli\.codex"/);
    assert.match(html, /aria-label="planCalibration\.session\.openChat"/);
    // The size, time and file are in the "i" tooltip left of Open chat, not on the card.
    assert.match(html, /aria-label="planCalibration\.session\.details"/);
    assert.doesNotMatch(html, /planCalibration\.session\.(messages|updated|file)|rollout-1\.jsonl/);
    assert.ok(html.indexOf("planCalibration.session.details") < html.indexOf("planCalibration.session.openChat"));
    assert.match(html, /planCalibration\.session\.openChat/);
    // A run stays a plain row; a CLI stop with no chat file is a card with no Open chat.
    assert.match(html, /Tune the support bot/);
    assert.match(html, /role="img" aria-label="subscription\.cli\.claude"/);
    assert.equal(html.match(/planCalibration\.session\.openChat/g)?.length, 1);
    assert.ok(html.indexOf("Speed up the tests") < html.indexOf("planCalibration.start<"), "Start stays under the list");
  });

  void it("renders the chat read-only, with a note when the backend capped it", () => {
    const full = renderToStaticMarkup(<CliChatView chat={chat} />);
    assert.match(full, /Now run them in parallel/);
    assert.match(full, /shell/);
    assert.match(full, /planCalibration\.session\.clipped/);
    assert.doesNotMatch(full, /planCalibration\.session\.capped/);
    assert.doesNotMatch(full, /<(textarea|input)/);
    const capped = renderToStaticMarkup(<CliChatView chat={{ ...chat, total: 900 }} />);
    assert.match(capped, /planCalibration\.session\.capped/);
    assert.match(renderToStaticMarkup(<CliChatView chat={{ ...chat, messages: [] }} />), /planCalibration\.session\.empty/);
  });

  void it("reads the chat by pid when the dialog opens, and says so when the read fails", async () => {
    const container = document.createElement("div");
    document.body.append(container);
    const root = createRoot(container);
    const load = mock.fn((_pid: number) => Promise.resolve(chat));
    try {
      await act(async () => {
        root.render(<CliSessionChatDialog pid={5151} cli="codex" title="Speed up the tests" open onOpenChange={() => {}} load={load} />);
      });
      assert.deepEqual(load.mock.calls.map((call) => call.arguments[0]), [5151]);
      assert.match(document.body.innerHTML, /planCalibration\.session\.readOnly/);
      assert.match(document.body.innerHTML, /12 passed|shell/);
      const fail = () => Promise.reject(new Error("404"));
      await act(async () => {
        root.render(<CliSessionChatDialog pid={6161} cli="codex" title="Gone" open onOpenChange={() => {}} load={fail} />);
      });
      assert.match(document.body.innerHTML, /planCalibration\.session\.loadFailed/);
    } finally {
      await act(async () => root.unmount());
      container.remove();
    }
  });
});

void describe("PlanCalibrationView schedule note", () => {
  void it("shows the schedule note in a tooltip when the info button gets keyboard focus", async () => {
    const container = document.createElement("div");
    document.body.append(container);
    const root = createRoot(container);
    try {
      await act(async () => {
        root.render(
          <TooltipProvider>
            <PlanCalibrationView state={idle} failed={false} {...actions} />
          </TooltipProvider>,
        );
      });
      const info = container.querySelector<HTMLButtonElement>('button[aria-label="planCalibration.schedule.about"]');
      assert.ok(info);
      assert.equal(document.querySelector('[role="tooltip"]'), null);
      await act(async () => {
        info.focus();
      });
      assert.match(document.querySelector('[role="tooltip"]')?.textContent ?? "", /planCalibration\.schedule\.note/);
    } finally {
      await act(async () => root.unmount());
      container.remove();
    }
  });
});

void describe("PlanCalibrationView info tooltips", () => {
  void it("shows the intro and the session's size, time and file when their info buttons get keyboard focus", async () => {
    const container = document.createElement("div");
    document.body.append(container);
    const root = createRoot(container);
    const tipFor = async (label: string) => {
      const info = container.querySelector<HTMLButtonElement>(`button[aria-label="${label}"]`);
      assert.ok(info, label);
      await act(async () => {
        info.focus();
      });
      const text = document.querySelector('[role="tooltip"]')?.textContent ?? "";
      await act(async () => {
        info.blur();
      });
      return text;
    };
    try {
      await act(async () => {
        root.render(
          <TooltipProvider>
            <PlanCalibrationView state={withSession} failed={false} {...actions} />
          </TooltipProvider>,
        );
      });
      assert.match(await tipFor("planCalibration.about"), /planCalibration\.intro/);
      const details = await tipFor("planCalibration.session.details");
      // The card already shows the chat name, so the tooltip does not repeat it.
      assert.doesNotMatch(details, /Speed up the tests/);
      assert.match(details, /planCalibration\.session\.messages.*12/);
      assert.match(details, /planCalibration\.session\.updated/);
      assert.match(details, /planCalibration\.session\.file/);
      assert.match(details, /\/Users\/me\/\.codex\/sessions\/2026\/11\/20\/rollout-1\.jsonl/);
    } finally {
      await act(async () => root.unmount());
      container.remove();
    }
  });
});

void describe("PlanCalibrationView info tap", () => {
  void it("opens the tooltip on a first tap and closes it on a second tap", async () => {
    const container = document.createElement("div");
    document.body.append(container);
    const root = createRoot(container);
    // A browser commits the pointerdown before the click runs, so each event gets its own act.
    const tap = async (button: HTMLButtonElement) => {
      await act(async () => {
        const down = new dom.window.MouseEvent("pointerdown", { bubbles: true, cancelable: true });
        Object.defineProperty(down, "pointerType", { value: "touch" });
        button.dispatchEvent(down);
      });
      await act(async () => {
        dom.window.document.dispatchEvent(new dom.window.MouseEvent("pointerup", { bubbles: true }));
      });
      await act(async () => {
        button.click();
      });
    };
    try {
      await act(async () => {
        root.render(
          <TooltipProvider>
            <PlanCalibrationView state={idle} failed={false} {...actions} />
          </TooltipProvider>,
        );
      });
      const info = container.querySelector<HTMLButtonElement>('button[aria-label="planCalibration.about"]');
      assert.ok(info);
      await tap(info);
      assert.match(document.querySelector('[role="tooltip"]')?.textContent ?? "", /planCalibration\.intro/);
      await tap(info);
      assert.equal(document.querySelector('[role="tooltip"]'), null);
    } finally {
      await act(async () => root.unmount());
      container.remove();
    }
  });
});

void describe("PlanCalibrationView start", () => {
  void it("asks for a confirm before it starts", async () => {
    const onStart = mock.fn(() => Promise.resolve("started" as const));
    const container = document.createElement("div");
    document.body.append(container);
    const root = createRoot(container);
    const button = (text: string) =>
      [...document.querySelectorAll("button")].find((item) => item.textContent === text);
    try {
      await act(async () => {
        root.render(
          <TooltipProvider>
            <PlanCalibrationView state={idle} failed={false} {...actions} onStart={onStart} />
          </TooltipProvider>,
        );
      });
      await act(async () => {
        button("planCalibration.start")?.click();
      });
      assert.equal(onStart.mock.callCount(), 0);
      assert.match(document.body.innerHTML, /planCalibration\.confirmTitle/);
      assert.match(document.body.innerHTML, /planCalibration\.warning/);
      const confirm = button("planCalibration.confirm");
      assert.ok(confirm);
      await act(async () => {
        confirm.click();
      });
      assert.equal(onStart.mock.callCount(), 1);
    } finally {
      act(() => root.unmount());
    }
  });

  // The card does not poll while idle, so Start reads the state again before the confirm.
  const pressStart = async (stale: CalibrationState, fresh: CalibrationState | null) => {
    const container = document.createElement("div");
    document.body.append(container);
    const root = createRoot(container);
    const onRefresh = mock.fn(() => Promise.resolve(fresh));
    function Card() {
      const [state, setState] = React.useState(stale);
      const refresh = async () => {
        const next = await onRefresh();
        if (next) setState(next);
        return next;
      };
      return <PlanCalibrationView state={state} failed={false} {...actions} onRefresh={refresh} />;
    }
    await act(async () =>
      root.render(
        <TooltipProvider>
          <Card />
        </TooltipProvider>,
      ),
    );
    await act(async () => {
      [...document.querySelectorAll("button")].find((item) => item.textContent === "planCalibration.start")?.click();
    });
    const dialog = document.querySelector('[role="alertdialog"], [role="dialog"]');
    const html = { dialog: dialog?.innerHTML ?? null, body: document.body.innerHTML };
    act(() => root.unmount());
    container.remove();
    return { onRefresh, ...html };
  };

  void it("reads the state again on Start and confirms with the fresh stop list", async () => {
    const fresh: CalibrationState = {
      ...idle,
      would_stop: [{ kind: "cli_process", label: "codex", pid: 777 }],
    };
    const { onRefresh, dialog } = await pressStart(idle, fresh);
    assert.equal(onRefresh.mock.callCount(), 1);
    assert.ok(dialog, "the confirm opens");
    assert.match(dialog, /role="img" aria-label="subscription\.cli\.codex"/);
    assert.doesNotMatch(dialog, /Tune the support bot/);
  });

  void it("says nothing stops in the confirm when the fresh list is empty", async () => {
    const { dialog } = await pressStart(idle, { ...idle, would_stop: [] });
    assert.ok(dialog, "the confirm opens");
    assert.match(dialog, /planCalibration\.wouldStop\.none/);
  });

  void it("does not open the confirm when the fresh state is running", async () => {
    // A scheduled calibration can start between the last read and the press.
    const { dialog, body } = await pressStart(idle, {
      ...idle,
      status: "running",
      started_at: "2026-11-20T10:00:00Z",
    });
    assert.equal(dialog, null);
    assert.doesNotMatch(body, /planCalibration\.(confirmTitle|loadFailed)/);
    assert.match(body, /planCalibration\.running/);
  });

  void it("does not open the confirm when the fresh read fails", async () => {
    const { dialog, body } = await pressStart(idle, null);
    assert.equal(dialog, null);
    assert.doesNotMatch(body, /planCalibration\.confirmTitle/);
    assert.match(body, /planCalibration\.loadFailed/);
  });
});

void describe("usePlanCalibration", () => {
  void it("polls while a calibration runs, stops when it ends, and starts with a confirm", async () => {
    mock.timers.enable({ apis: ["setInterval"] });
    // The hook calls the jsdom window's timers, so route them to the mocked ones.
    Object.assign(dom.window, {
      setInterval: (...args: Parameters<typeof setInterval>) => setInterval(...args),
      clearInterval: (id: ReturnType<typeof setInterval>) => clearInterval(id),
    });
    const realFetch = globalThis.fetch;
    const answers: CalibrationState[] = [{ ...idle, status: "running" }, { ...idle, status: "running" }, done];
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    globalThis.fetch = (input: RequestInfo | URL, init?: RequestInit) => {
      calls.push({ url: String(input), init });
      const body = String(input).endsWith("/start") ? {} : (answers.shift() ?? done);
      return Promise.resolve(new Response(JSON.stringify(body), { status: String(input).endsWith("/start") ? 202 : 200 }));
    };
    let status: string | undefined;
    function Probe() {
      status = usePlanCalibration().state?.status;
      return null;
    }
    const container = document.createElement("div");
    document.body.append(container);
    const root = createRoot(container);
    const tick = async () => {
      await act(async () => {
        mock.timers.tick(CALIBRATION_POLL_MS);
        // The fetch answer settles over a few promise turns.
        await new Promise((resolve) => setImmediate(resolve));
      });
    };
    try {
      await act(async () => {
        root.render(<Probe />);
        await new Promise((resolve) => setImmediate(resolve));
      });
      assert.equal(status, "running");
      await tick();
      assert.equal(status, "running");
      await tick();
      assert.equal(status, "done");
      const reads = calls.length;
      await tick();
      assert.equal(calls.length, reads);
      assert.ok(calls.every((call) => call.url.startsWith("https://api.example.test/local/plan-calibration")));

      assert.equal(await startCalibration(), "started");
      const start = calls.at(-1);
      assert.ok(start?.url.endsWith("/local/plan-calibration/start"));
      assert.equal(start?.init?.method, "POST");
      assert.deepEqual(JSON.parse(String(start?.init?.body)), { confirm: true });
    } finally {
      act(() => root.unmount());
      mock.timers.reset();
      globalThis.fetch = realFetch;
    }
  });
});

void describe("PlanCalibrationView schedule editor", () => {
  const mount = async (state: CalibrationState, onSchedule: (rule: ScheduleRule | null) => Promise<boolean>) => {
    const container = document.createElement("div");
    document.body.append(container);
    const root = createRoot(container);
    await act(async () => {
      root.render(
        <TooltipProvider>
          <PlanCalibrationView state={state} failed={false} {...actions} onSchedule={onSchedule} />
        </TooltipProvider>,
      );
    });
    const button = (label: string) => container.querySelector<HTMLButtonElement>(`button[aria-label="${label}"]`);
    const click = async (el: HTMLElement | null) => {
      assert.ok(el);
      await act(async () => {
        el.click();
      });
    };
    const cleanup = async () => {
      await act(async () => root.unmount());
      container.remove();
    };
    return { container, button, click, cleanup };
  };

  void it("sets up a schedule with the optimization rerun editor and sends its rule", async () => {
    const sent: Array<ScheduleRule | null> = [];
    const view = await mount(idle, (rule) => {
      sent.push(rule);
      return Promise.resolve(true);
    });
    try {
      await view.click(view.button("continuous_tab.schedule.edit"));
      assert.ok(view.button("continuous_tab.schedule.save"));
      // A card with no schedule has nothing to turn off.
      assert.doesNotMatch(view.container.innerHTML, /planCalibration\.schedule\.turnOff/);
      // A calibration repeats at most once a day, so the editor offers no hourly choice.
      assert.match(view.container.innerHTML, /continuous_tab\.schedule\.preset\.daily/);
      assert.doesNotMatch(view.container.innerHTML, /continuous_tab\.schedule\.(preset|unit)\.hourly/);
      await view.click(view.button("continuous_tab.schedule.save"));
      // The editor starts from the same default rule as a new optimization rerun.
      assert.deepEqual(sent, [defaultRule(browserTimeZone())]);
      // A saved rule closes the editor.
      assert.equal(view.button("continuous_tab.schedule.save"), null);
    } finally {
      await view.cleanup();
    }
  });

  void it("picks the time in the custom time picker", async () => {
    const sent: Array<ScheduleRule | null> = [];
    const view = await mount(done, (rule) => {
      sent.push(rule);
      return Promise.resolve(true);
    });
    try {
      await view.click(view.button("continuous_tab.schedule.edit"));
      await view.click(view.container.querySelector<HTMLButtonElement>("#calibration-schedule-time"));
      const column = (index: number) => document.querySelectorAll<HTMLElement>("[data-slot=popover-content] [role=group]")[index];
      const option = (index: number, text: string) =>
        [...(column(index)?.querySelectorAll("button") ?? [])].find((b) => b.textContent === text) ?? null;
      // en reads a 12-hour clock: hour, minute, then AM or PM.
      await view.click(option(0, "6"));
      await view.click(option(1, "45"));
      await view.click(option(2, "PM"));
      await view.click(view.button("continuous_tab.schedule.save"));
      assert.equal(sent[0]?.time, "18:45");
    } finally {
      await view.cleanup();
    }
  });

  void it("edits the saved rule and turns the schedule off with null", async () => {
    const sent: Array<ScheduleRule | null> = [];
    const view = await mount(done, (rule) => {
      sent.push(rule);
      return Promise.resolve(true);
    });
    try {
      await view.click(view.button("continuous_tab.schedule.edit"));
      const turnOff = [...view.container.querySelectorAll("button")].find((b) =>
        /planCalibration\.schedule\.turnOff/.test(b.textContent ?? ""),
      );
      await view.click(turnOff ?? null);
      assert.deepEqual(sent, [null]);
    } finally {
      await view.cleanup();
    }
  });

  void it("keeps the editor open and shows the error when the save fails", async () => {
    const view = await mount(idle, () => Promise.resolve(false));
    try {
      await view.click(view.button("continuous_tab.schedule.edit"));
      await view.click(view.button("continuous_tab.schedule.save"));
      assert.ok(view.button("continuous_tab.schedule.save"));
      assert.match(view.container.innerHTML, /planCalibration\.schedule\.failed/);
    } finally {
      await view.cleanup();
    }
  });
});
