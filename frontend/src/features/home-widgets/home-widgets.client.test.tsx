/*
 * Mounts the widgets section of Settings in jsdom with a fake backend.
 * home-widgets.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { Module } from "node:module";
import { after, afterEach, beforeEach, test } from "node:test";
import { fileURLToPath } from "node:url";
import * as React from "react";
import { createJiti } from "jiti";
import { JSDOM } from "jsdom";
import type { HomeWidgetsState } from "@/features/local-engine/types";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type * as HomeWidgets from "./index";
import type * as Section from "./components/HomeWidgetsSection";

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

const pushed: string[] = [];
const toasts: string[] = [];
let settingsOpen = true;
let cliModel: string | null = "claude-code/test";
stub("react", React as unknown as Record<string, unknown>);
// The package has another file for `import` than for `require`.
stub(
  "react-toastify",
  { toast: { error: (message: string) => toasts.push(message), success: (message: string) => toasts.push(message) } },
  fileURLToPath(import.meta.resolve("react-toastify")),
);
stub("next/navigation", { useRouter: () => ({ push: (href: string) => pushed.push(href) }) });
stub("@/features/settings", {
  useSettingsActions: () => ({ setOpen: (open: boolean) => (settingsOpen = open) }),
  composerSeed: () => ({ model: null, effort: null }),
  readPref: () => "supervised",
});
stub("@/features/local-runtime", {
  ...(await jiti.import<Record<string, unknown>>("@/features/local-runtime/hooks/use-engine-ready")),
  localAgentModel: async () => cliModel,
  localAgentEffort: () => null,
  hostCliProvider: (model: string | null) => (model ? "claude" : null),
  loadAccounts: async () => ({ data: null }),
  turnAccount: () => "first",
  engineAccountId: () => "claude",
  engineModelChoice: (model: string) => ({ account: "claude", model }),
});
stub("@/features/devices", await jiti.import("@/features/devices/hooks/use-engine-on"));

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
  const answer = (await answers[method]?.()) ?? null;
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

const { HomeWidgetsSection } = await jiti.import<typeof HomeWidgets>("./index.ts");
const { HomeWidgetsOfEngine } = await jiti.import<typeof Section>("./components/HomeWidgetsSection.tsx");

const WATCH = "homeWidgets/watch";
const state: HomeWidgetsState = {
  widgets: [
    {
      id: "prs",
      title: "Pull requests",
      elements: [],
      chat: { id: "chat-9", title: "PR widget" },
      refreshedAt: new Date().toISOString(),
      busy: null,
      failure: null,
    },
  ],
  inWork: [],
};
const show = async () => {
  await act(async () => view.render(<HomeWidgetsOfEngine />));
  await settle();
};
const type = (value: string) =>
  act(async () => {
    const area = document.querySelector("textarea")!;
    Object.getOwnPropertyDescriptor(dom.window.HTMLTextAreaElement.prototype, "value")!.set!.call(area, value);
    area.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
type Turn = { chatId: string; text: string; title: string; folder: string };

beforeEach(() => {
  calls.length = 0;
  toasts.length = 0;
  answers = {};
  engineState = "ready";
  lines.clear();
  pushed.length = 0;
  settingsOpen = true;
  cliModel = "claude-code/test";
  view = createRoot(host);
});
afterEach(() => act(async () => view.unmount()));
after(() => dom.window.close());

void test("Settings has the widgets section while the engine is on", async () => {
  await act(async () => view.render(<HomeWidgetsSection />));
  await settle();
  assert.ok(text().includes("Home screen widgets"));
  assert.ok(lines.has(WATCH));
});

const tapped: HomeWidgetsState = {
  widgets: [
    {
      ...state.widgets[0]!,
      elements: [
        { type: "list", toggleable: true, items: [{ text: "Milk" }, { text: "Bread", done: true }] },
        { type: "counter", label: "Cups", value: 2, step: 2 },
        {
          type: "row",
          items: [
            { type: "button", label: "Site", action: { type: "url", url: "https://example.com/" } },
            { type: "button", label: "Again", action: { type: "prompt", text: "Look again" } },
            { type: "button", label: "Nightly", action: { type: "task", taskId: "task-1" } },
          ],
        },
        { type: "list", items: [{ text: "Read only", done: false }] },
      ],
    },
  ],
  inWork: [],
};
const milk = () => document.querySelector('[role="checkbox"][aria-label="Milk"]')!.getAttribute("aria-checked");
const plus = () => document.querySelector('[aria-label$="count_up"], [aria-label="Cups: more"]') as HTMLButtonElement;

void test("taps show at once, count from the last tap, and go back when the engine does not take them", async () => {
  const answered: Array<(taken: Response) => void> = [];
  const reply = (taken: unknown, status = 200) => act(async () => answered.shift()!(json(taken, status)));
  answers["homeWidgets/edit"] = () => new Promise<Response>((done) => answered.push(done));
  await show();
  await send(WATCH, tapped);
  assert.equal(document.querySelector('[aria-label="Read only"]'), null);
  await press("Milk");
  assert.equal(milk(), "true");
  await act(async () => plus().click());
  await act(async () => plus().click());
  await settle();
  const counted = () => plus().previousElementSibling!.textContent;
  assert.equal(counted(), "6");
  // The second tap waits for the first.
  assert.equal(called("homeWidgets/edit").length, 1);
  await reply({ result: true });
  await settle();
  await reply({ result: true });
  await settle();
  await reply({ result: false });
  await settle();
  assert.deepEqual(called("homeWidgets/edit"), [
    ["prs", { type: "item", element: 0, item: 0, text: "Milk", done: true }],
    ["prs", { type: "counter", element: 1, label: "Cups", value: 4 }],
    ["prs", { type: "counter", element: 1, label: "Cups", value: 6 }],
  ]);
  assert.equal(milk(), "true");
  assert.equal(counted(), "2");
  assert.equal(toasts.length, 1);
  // The engine's own list wins over a saved tap.
  await send(WATCH, tapped);
  assert.equal(milk(), "false");
  await press("Milk");
  await reply({ code: "internal", message: "raw engine text" }, 500);
  await settle();
  assert.equal(milk(), "false");
  assert.equal(toasts[1], "That did not work. Try again.");
});

void test("a button opens its address, writes to the widget's chat, or runs its task", async () => {
  await show();
  await send(WATCH, tapped);
  const site = document.querySelector('a[href="https://example.com/"]')!;
  assert.equal(site.getAttribute("rel"), "noopener noreferrer");
  await press("Again");
  await press("Nightly");
  assert.deepEqual(called("homeWidgets/ask"), [["chat-9", "Look again"]]);
  assert.deepEqual(called("schedules/runNow"), [["task-1"]]);
  assert.equal(toasts.length, 2);
  await send(WATCH, { ...tapped, widgets: [{ ...tapped.widgets[0], chat: null }] });
  assert.equal(button("Again")!.disabled, true);
});

void test("the section is absent while the engine is off", async () => {
  engineState = "off";
  await show();
  assert.equal(host.textContent, "");
});

void test("loading, then the empty state, whose button asks an agent in a new chat", async () => {
  answers["homeWidgets/track"] = () => "request-1";
  await show();
  assert.ok(document.querySelector('[aria-label="Loading your widgets"]'));
  await send(WATCH, { widgets: [], inWork: [] });
  assert.ok(text().includes("No widgets yet"));
  await press("New widget");
  await type("Show my open pull requests");
  await press("Ask an agent");
  const [[tracked]] = called("homeWidgets/track") as [[Record<string, string>]];
  const [turn] = called("turns") as [Turn];
  assert.deepEqual(tracked, { kind: "new", chatId: turn.chatId, request: "Show my open pull requests" });
  assert.ok(turn.text.includes("Show my open pull requests") && turn.text.includes("t3_widget_set"));
  assert.equal(turn.title, "Show my open pull requests");
  assert.equal(turn.folder, "");
  assert.deepEqual(calls.map((call) => call.method), ["homeWidgets/track", "turns"]);
});

void test("a turn that does not start leaves no request behind", async () => {
  answers["homeWidgets/track"] = () => "request-1";
  answers.turns = () => json({ code: "internal", message: "raw engine text" }, 500);
  await show();
  await send(WATCH, { widgets: [], inWork: [] });
  await press("New widget");
  await type("Show the last test run");
  await press("Ask an agent");
  assert.deepEqual(called("homeWidgets/dismiss"), [["request-1"]]);
  assert.deepEqual(toasts, ["The agent did not start. Open a new chat, check its model, then try again."]);
});

void test("without a model that runs on this computer nothing is asked", async () => {
  cliModel = null;
  await show();
  await send(WATCH, { widgets: [], inWork: [] });
  await press("New widget");
  await type("Show the last test run");
  await press("Ask an agent");
  assert.deepEqual(calls, []);
  assert.equal(toasts.length, 1);
});

void test("refresh uses the widget's chat, and a new chat when that one is gone", async () => {
  await show();
  await send(WATCH, state);
  await press("Refresh now");
  const [[id, chat, prompt]] = called("homeWidgets/refresh") as [[string, string, string]];
  assert.deepEqual([id, chat], ["prs", "chat-9"]);
  assert.ok(prompt.includes("prs"));
  assert.deepEqual(called("turns"), []);
  answers["homeWidgets/refresh"] = () => json({ code: "not_found", message: "gone" }, 404);
  answers["homeWidgets/track"] = () => "request-2";
  await press("Refresh now");
  const [[tracked]] = called("homeWidgets/track") as [[Record<string, string>]];
  assert.equal(tracked.kind, "refreshing");
  assert.equal(tracked.widgetId, "prs");
  assert.equal(called("turns").length, 1);
});

void test("change names the widget, remove asks first, and its chat opens", async () => {
  answers["homeWidgets/track"] = () => "request-3";
  await show();
  await send(WATCH, state);
  await press("Change");
  await type("Only the newest three");
  await press("Ask an agent");
  const [[tracked]] = called("homeWidgets/track") as [[Record<string, string>]];
  assert.deepEqual([tracked.kind, tracked.widgetId], ["changing", "prs"]);
  await press("Open its chat: PR widget");
  assert.equal(settingsOpen, false);
  assert.deepEqual(pushed, ["/chat?chat=chat-9"]);
  await press("Remove");
  assert.deepEqual(called("homeWidgets/remove"), []);
  const confirm = [...document.querySelectorAll('[role="dialog"] button, [role="alertdialog"] button')].find(
    (each) => each.textContent?.trim() === "Remove",
  ) as HTMLButtonElement;
  await act(async () => confirm.click());
  await settle();
  assert.deepEqual(called("homeWidgets/remove"), [["prs"]]);
});

void test("a failed refresh and a failed request say why", async () => {
  await show();
  await send(WATCH, {
    widgets: [{ ...state.widgets[0], failure: "agent_failed" }],
    inWork: [{ id: "request-4", request: "Show the weather", chatId: "chat-4", failure: "not_written" }],
  });
  assert.ok(text().includes("The agent stopped because of an error."));
  assert.ok(text().includes("Not made. The agent finished without a result."));
  await press("Take off the list");
  assert.deepEqual(called("homeWidgets/dismiss"), [["request-4"]]);
});

void test("a list that does not load can be read again", async () => {
  answers[WATCH] = () => json({ code: "internal", message: "raw engine text" }, 500);
  await show();
  assert.ok(text().includes("Could not load your widgets"));
  assert.ok(!text().includes("raw engine text"));
  delete answers[WATCH];
  await press("Try again");
  await send(WATCH, state);
  assert.ok(text().includes("Pull requests"));
});
