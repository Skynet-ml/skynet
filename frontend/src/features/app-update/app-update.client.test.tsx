/*
 * Mounts the Mac app's update control and its settings rows in jsdom with a fake preload bridge.
 * app-update.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { UpdateSnapshot as Snapshot, UpdateState as State } from "./types";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "http://127.0.0.1/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  // The policy note's imports load provider logos, which read these at import.
  customElements: dom.window.customElements,
  matchMedia: () => ({ matches: false, addListener() {}, removeListener() {}, addEventListener() {}, removeEventListener() {} }),
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  DocumentFragment: dom.window.DocumentFragment,
  KeyboardEvent: dom.window.KeyboardEvent,
  HTMLInputElement: dom.window.HTMLInputElement,
  NodeFilter: dom.window.NodeFilter,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  MouseEvent: dom.window.MouseEvent,
  DOMRect: dom.window.DOMRect,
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

// jsdom has no scrolling, which the open channel list calls.
dom.window.Element.prototype.scrollIntoView = () => undefined;

const { createRoot } = await import("react-dom/client");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { formatTimeLeft } = await import("@/shared/lib/formatters");
const { AppUpdateControl, AppUpdateSettings } = await import("./index");
const { UPDATE_REMINDER_KEY } = await import("./hooks/use-reminder");
const { updateProgressLabel } = await import("./lib/progress");

const READY: State = { kind: "ready", version: "2.0.0" };
let chatAnswer: () => Response = () => Response.json([]);
const reads: string[] = [];
globalThis.fetch = (async (input: RequestInfo | URL) => {
  const url = String(input instanceof Request ? input.url : input);
  if (!url.includes("/agent/conversations")) return Response.json({}, { status: 404 });
  reads.push(url);
  return chatAnswer();
}) as typeof fetch;

function fakeBridge(state: State | null, rest: Partial<Snapshot> = {}) {
  let listener: ((snapshot: Snapshot | null) => void) | null = null;
  const snapshot = (next: State): Snapshot => ({
    state: next,
    version: "1.0.0",
    checkedAt: null,
    channel: null,
    notes: [],
    ...rest,
  });
  const calls: string[] = [];
  const bridge = {
    calls,
    updateState: async () => (state ? snapshot(state) : null),
    checkForUpdate: async () => void calls.push("check"),
    downloadUpdate: async () => void calls.push("download"),
    installUpdate: async () => void calls.push("install"),
    setUpdateChannel: async (channel: string) => void calls.push(channel),
    onUpdateState: (next: typeof listener) => {
      listener = next;
      return () => {
        listener = null;
      };
    },
    push: (next: State) => listener?.(snapshot(next)),
    subscribed: () => listener !== null,
  };
  (dom.window as unknown as { skynetDesktop?: unknown }).skynetDesktop = bridge;
  return bridge;
}

async function mount(ui: React.ReactNode = <AppUpdateControl />) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => {
    root.render(<TooltipProvider>{ui}</TooltipProvider>);
  });
  return {
    container,
    unmount: async () => {
      await React.act(async () => root.unmount());
      container.remove();
    },
  };
}

const named = (label: string, within: ParentNode = document) =>
  [...within.querySelectorAll<HTMLButtonElement>("button")].find(
    (button) => (button.getAttribute("aria-label") ?? button.textContent)?.trim() === label,
  );

afterEach(() => {
  delete (dom.window as unknown as { skynetDesktop?: unknown }).skynetDesktop;
  dom.window.localStorage.clear();
  chatAnswer = () => Response.json([]);
  reads.length = 0;
});
after(() => dom.window.close());

void test("the web, and an app that cannot update, show nothing", async () => {
  const web = await mount(<><AppUpdateControl /><AppUpdateSettings /></>);
  assert.equal(web.container.innerHTML, "");
  await web.unmount();
  fakeBridge(null);
  const off = await mount(<><AppUpdateControl /><AppUpdateSettings /></>);
  assert.equal(off.container.innerHTML, "");
  await off.unmount();
});

void test("the sidebar goes from download to ready, and is quiet about a check", async () => {
  const bridge = fakeBridge({ kind: "current" });
  const view = await mount();
  assert.equal(view.container.innerHTML, "");
  await React.act(async () => bridge.push({ kind: "failed", version: null, step: "check" }));
  assert.equal(view.container.innerHTML, "");
  await React.act(async () => bridge.push({ kind: "available", version: "2.0.0" }));
  await React.act(async () => named("Download version 2.0.0")!.click());
  assert.deepEqual(bridge.calls, ["download"]);
  await React.act(async () =>
    bridge.push({ kind: "downloading", version: "2.0.0", progress: null }),
  );
  assert.equal(named("Downloading version 2.0.0")?.getAttribute("aria-disabled"), "true");
  await React.act(async () => bridge.push({ kind: "failed", version: "2.0.0", step: "download" }));
  await React.act(async () => named("The update did not download. Try again.")!.click());
  assert.deepEqual(bridge.calls, ["download", "download"]);
  await view.unmount();
  assert.equal(bridge.subscribed(), false, "unmount removes the listener");
});

void test("a restart asks first and names the chats of this computer", async () => {
  chatAnswer = () =>
    Response.json([
      { id: "a", title: "Fix the build", activity: "working" },
      { id: "b", title: "", activity: "waiting" },
      { id: "c", title: "Old chat", activity: "idle" },
    ]);
  const bridge = fakeBridge(READY, { notes: ["Faster start"] });
  const view = await mount();
  await React.act(async () => named("Restart to update to version 2.0.0")!.click());
  const dialog = document.querySelector("[role='alertdialog'],[role='dialog']");
  assert.match(dialog?.textContent ?? "", /Working now\s*Fix the build/);
  assert.match(dialog?.textContent ?? "", /Waiting for your answer/);
  assert.match(dialog?.textContent ?? "", /Faster start/);
  assert.doesNotMatch(dialog?.textContent ?? "", /Old chat/);
  assert.deepEqual(bridge.calls, [], "nothing installs before the answer");
  await React.act(async () => named("Install and restart")!.click());
  assert.deepEqual(bridge.calls, ["install"]);
  await view.unmount();
});

void test("unreadable chats never look like no working chats", async () => {
  chatAnswer = () => Response.json({}, { status: 500 });
  fakeBridge(READY);
  const view = await mount();
  await React.act(async () => named("Restart to update to version 2.0.0")!.click());
  const text = document.querySelector("[role='alertdialog'],[role='dialog']")?.textContent ?? "";
  assert.ok(text.length > 0);
  assert.doesNotMatch(text, /No chat is working now/);
  await view.unmount();
});

void test("the settings rows show the version, check, and hide the channel", async () => {
  const bridge = fakeBridge({ kind: "current" });
  const view = await mount(<AppUpdateSettings />);
  assert.match(view.container.textContent ?? "", /Skynet 1\.0\.0/);
  assert.match(view.container.textContent ?? "", /Not checked for updates yet/);
  assert.doesNotMatch(view.container.textContent ?? "", /Update channel/);
  await React.act(async () => named("Check now")!.click());
  assert.deepEqual(bridge.calls, ["check"]);
  await React.act(async () => bridge.push({ kind: "failed", version: null, step: "check" }));
  assert.match(view.container.textContent ?? "", /Could not check for updates/);
  await React.act(async () => named("Try again")!.click());
  assert.deepEqual(bridge.calls, ["check", "check"]);
  await view.unmount();
});

void test("a channel change asks first, then tells the app", async () => {
  const bridge = fakeBridge({ kind: "current" }, { channel: "stable" });
  const view = await mount(<AppUpdateSettings />);
  const trigger = () => dom.window.document.querySelector<HTMLElement>('[aria-label="Update channel"]')!;
  assert.match(view.container.textContent ?? "", /Tested versions only/);
  const choose = async () => {
    await React.act(async () => {
      trigger().focus();
      trigger().dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true }));
    });
    const preview = [...dom.window.document.querySelectorAll<HTMLElement>('[role="option"]')].find((option) =>
      /Preview/.test(option.textContent ?? ""),
    )!;
    await React.act(async () => {
      preview.focus();
      preview.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    });
  };
  await choose();
  assert.deepEqual(bridge.calls, []);
  await React.act(async () => named("Switch")!.click());
  assert.deepEqual(bridge.calls, ["preview"]);
  await view.unmount();
});

void test("the settings say who turned the preview versions off", async () => {
  fakeBridge({ kind: "current" }, { channel: "preview", previewOffBy: "Acme" });
  const view = await mount(<AppUpdateSettings />);
  assert.match(view.container.textContent ?? "", /Acme turned off preview versions/);
  assert.equal((named("Check now") as HTMLButtonElement).disabled, true);
  await view.unmount();
});

void test("the settings say why the app stays on its version after a channel switch", async () => {
  for (const [reason, text] of [
    ["database", /Cannot switch to version 1\.9\.0 yet, because it cannot read the database/],
    ["unknown", /version 1\.9\.0, because it does not say which databases/],
  ] as const) {
    fakeBridge({ kind: "current" }, { channel: "stable", switchBlock: { version: "1.9.0", reason } });
    const view = await mount(<AppUpdateSettings />);
    assert.match(view.container.textContent ?? "", text);
    await view.unmount();
  }
});

void test("a stored reminder hides the ready button until its time", async () => {
  fakeBridge(READY);
  dom.window.localStorage.setItem(UPDATE_REMINDER_KEY, String(Date.now() + 60_000));
  const hidden = await mount();
  assert.equal(hidden.container.querySelector("button"), null);
  await hidden.unmount();
  dom.window.localStorage.setItem(UPDATE_REMINDER_KEY, String(Date.now() - 1));
  const shown = await mount();
  assert.ok(named("Restart to update to version 2.0.0"));
  await shown.unmount();
});

void test("Remind me in one hour hides the button and shows it again after an hour", async () => {
  fakeBridge(READY);
  const realSetTimeout = dom.window.setTimeout;
  const realNow = Date.now;
  const timers: Array<{ fn: () => void; ms: number }> = [];
  dom.window.setTimeout = ((fn: () => void, ms: number) => {
    timers.push({ fn, ms });
    return timers.length;
  }) as typeof dom.window.setTimeout;
  const view = await mount();
  try {
    await React.act(async () => {
      named("Restart to update to version 2.0.0")!.dispatchEvent(
        new dom.window.MouseEvent("contextmenu", { bubbles: true, clientX: 5, clientY: 5 }),
      );
    });
    const item = [...document.querySelectorAll<HTMLElement>("[role='menuitem']")].find(
      (el) => el.textContent === "Remind me in one hour",
    );
    assert.ok(item, "the context menu has the reminder item");
    const before = Date.now();
    await React.act(async () => item.click());
    assert.equal(view.container.querySelector("button"), null);
    const stored = Number(dom.window.localStorage.getItem(UPDATE_REMINDER_KEY));
    assert.ok(stored >= before + 3_600_000 && stored <= Date.now() + 3_600_000);
    const timer = timers.find((t) => t.ms > 3_500_000);
    assert.ok(timer, "a timer waits for the reminder time");
    Date.now = () => realNow() + 3_700_000;
    await React.act(async () => timer.fn());
    assert.ok(named("Restart to update to version 2.0.0"));
  } finally {
    Date.now = realNow;
    dom.window.setTimeout = realSetTimeout;
    await view.unmount();
  }
});

void test("the tooltip text gives the size and the time left", () => {
  const base = { received: 12_000_000, total: 40_000_000 };
  assert.equal(
    updateProgressLabel({ ...base, secondsLeft: 95 }, "en"),
    "Downloading update: 12 MB of 40 MB (30%) · about 2 min left",
  );
  assert.equal(
    updateProgressLabel({ ...base, secondsLeft: null }, "en"),
    "Downloading update: 12 MB of 40 MB (30%)",
  );
  assert.equal(
    updateProgressLabel({ received: 40_000_000, total: 40_000_000, secondsLeft: 0 }, "en"),
    "Downloading update: 40 MB of 40 MB (100%)",
  );
  assert.equal(updateProgressLabel({ received: 5, total: null, secondsLeft: null }, "en"), null);
  assert.equal(updateProgressLabel(null, "en"), null);
  assert.equal(formatTimeLeft(12, "en"), "15 sec");
  assert.equal(formatTimeLeft(0, "en"), "5 sec");
  assert.equal(formatTimeLeft(60, "en"), "1 min");
});

void test("an organization that turns the updates off shows who, with the version and no action", async () => {
  const bridge = fakeBridge({ kind: "available", version: "2.0.0" }, { managedBy: "Acme" });
  const view = await mount(<><AppUpdateControl /><AppUpdateSettings /></>);
  assert.equal(named("Download version 2.0.0"), undefined);
  assert.match(view.container.textContent ?? "", /1\.0\.0/);
  assert.match(view.container.textContent ?? "", /Acme locked this setting\./);
  const buttons = [...view.container.querySelectorAll("button")];
  assert.equal(buttons.length, 1);
  await React.act(async () => buttons[0]!.click());
  assert.deepEqual(bridge.calls, []);
  await view.unmount();
});
