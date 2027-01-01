/*
 * Mounts the Details tab in jsdom, against a fake engine.
 * details-tab.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, beforeEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { ChatFamily, ChatSummary, ComputerDisk, ComputerLoad, FamilyMember, WorktreeSetupProgress, WorktreeSetupStage } from "@/features/local-engine/types";

// The question picker's imports reach a stylesheet that Node cannot load.
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.endsWith(".css")) return { shortCircuit: true, url: "data:text/javascript," };
    return nextResolve(specifier, context);
  },
});

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  // The subagent model chip loads provider logos, which read these at import.
  customElements: dom.window.customElements,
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
  HTMLButtonElement: dom.window.HTMLButtonElement,
  Element: dom.window.Element,
  SVGElement: dom.window.SVGElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  DocumentFragment: dom.window.DocumentFragment,
  ShadowRoot: dom.window.ShadowRoot,
  MutationObserver: dom.window.MutationObserver,
  localStorage: dom.window.localStorage,
  sessionStorage: dom.window.sessionStorage,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  MouseEvent: dom.window.MouseEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: (cb: FrameRequestCallback) => setTimeout(() => cb(0), 0),
  DOMRect: class {
    static fromRect(rect: object): object {
      return { ...rect };
    }
    constructor(
      readonly x = 0,
      readonly y = 0,
    ) {}
  },
  cancelAnimationFrame: (id: number) => clearTimeout(id),
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = { apiUrl: "http://api.test", appVersion: "0", localMode: true };


const chat = (over: Partial<ChatSummary>): ChatSummary => ({
  id: "main",
  folder: "/code/app",
  title: "Main",
  status: "idle",
  unread: false,
  orderKey: null,
  model: { account: "claudeAgent", model: "opus", options: { effort: "high" } },
  permissionMode: "auto",
  interactionMode: "default",
  branch: null,
  worktreePath: null,
  pull: null,
  archived: false,
  pinned: false,
  done: false,
  autoDone: true,
  wakesAt: null,
  group: null,
  tags: [],
  needsAnswer: false,
  lastError: null,
  parentId: null,
  sideChat: false,
  started: true,
  createdAt: "2026-12-01T00:00:00Z",
  updatedAt: "2026-12-01T00:00:00Z",
  ...over,
});

const member = (over: Partial<FamilyMember>): FamilyMember => ({
  chatId: "x",
  relation: "subagent",
  sideChat: false,
  title: "x",
  status: "idle",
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
const FAMILY: ChatFamily = {
  mergeBackInto: null,
  members: [
    member({ chatId: "origin", relation: "parent", title: "Origin" }),
    member({ chatId: "side-1", relation: "fork", sideChat: true, title: "Why this way?" }),
    member({ chatId: "run", title: "Check the docs", status: "running", subagentId: "sub-1", canStop: true }),
    member({ chatId: "old", title: "Old search", status: "completed", subagentId: "sub-2" }),
  ],
};
const repository = {
  path: "",
  name: "app",
  submodule: false,
  status: {
    isRepository: true,
    hasRemote: true,
    branch: "feat/details",
    isDefaultBranch: false,
    files: [
      { path: "a.ts", added: 5, removed: 1 },
      { path: "b.ts", added: 2, removed: 3 },
    ],
    remote: { hasUpstream: true, ahead: 2, behind: 0, aheadOfDefault: 2, pullRequest: null },
  },
};
const task = { id: "t1", title: "Nightly check", enabled: true, chatId: "main", createdInChatId: null, nextRunAt: null };
const pull = "https://example.test/o/r/pull/7";
const FULL: Record<string, unknown> = {
  "git/watchRepositories": [repository],
  "pullRequests/watchLinks": [
    { repository: "o/r", number: 7, url: pull, title: "Add details", state: "open", isDraft: true, branch: null, watching: false },
  ],
  "browser/watchServers": [
    { host: "localhost", port: 5173, url: "http://localhost:5173/", name: "vite", pid: 1, chatId: "main" },
    { host: "localhost", port: 9999, url: "http://localhost:9999/", name: "other", pid: 2, chatId: "else" },
  ],
  "schedules/watch": { tasks: [task, { ...task, id: "t2", title: "Not mine", chatId: "else" }], timeZone: "UTC" },
};
const EMPTY: Record<string, unknown> = {
  "git/watchRepositories": [{ ...repository, status: { ...repository.status, isRepository: false, branch: null, files: [], remote: null } }],
  "pullRequests/watchLinks": [],
  "browser/watchServers": [],
  "schedules/watch": { tasks: [], timeZone: "UTC" },
};
const steps = [
  { step: "Read the code", status: "completed", duration_ms: 65_000 },
  { step: "Write the test", status: "in_progress" },
];
const GB = 1024 ** 3;
const computer = {
  cpu: 42,
  cores: 8,
  memoryFreeBytes: 4 * GB,
  memoryTotalBytes: 16 * GB,
  diskFreeBytes: null,
  diskTotalBytes: null,
  disks: [],
  diskLow: false,
  shortOf: ["memory"],
  power: null,
};
/** What the computer gives beside `computer`. */
let load: Partial<ComputerLoad> = {};
let watched = FULL;
/** The updates of the chat's stream, and what the setup of its worktree says. */
let updates: unknown[] = [];
let setup: WorktreeSetupProgress | null = null;
const stage = (id: WorktreeSetupStage["id"], over: Partial<WorktreeSetupStage> = {}): WorktreeSetupStage => ({
  id,
  status: "pending",
  startedAt: null,
  endedAt: null,
  percent: null,
  detail: null,
  tail: [],
  ...over,
});
const setupState = (over: Partial<WorktreeSetupProgress>): WorktreeSetupProgress => ({
  phase: "running",
  error: null,
  startedAt: new Date().toISOString(),
  endedAt: null,
  scriptName: null,
  stages: [],
  ...over,
});
const at = (seconds: number) => new Date(Date.UTC(2026, 0, 1, 0, 0, 0) + seconds * 1_000).toISOString();
let cancelled: unknown[] = [];
/** The repositories that the chat's worktree can still get, and whether the engine refuses one. */
let addable: Array<{ name: string; path: string }> = [];
let addFails = false;
let addCalls: unknown[] = [];
let family: ChatFamily | null = FAMILY;
let gitFails = false;
/** Whether the chat has an open CLI session, and whether the engine refuses to end it. */
let connected = false;
let disconnectFails = false;
let disconnected: unknown[] = [];
let followed: string[] = [];
let summaries: unknown[] = [];
const lines = (all: unknown[]) =>
  new Response(
    new ReadableStream({
      start: (c) => all.forEach((line) => c.enqueue(new TextEncoder().encode(`${JSON.stringify(line)}\n`))),
    }),
  );
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const { pathname } = new URL(String(input), "http://api.test");
  if (pathname.endsWith("/engine/status")) return Response.json({ state: "ready" });
  const name = Object.keys(FULL).find((each) => pathname.endsWith(`/v1/${each}`));
  if (name) {
    followed.push(name);
    if (gitFails && name === "git/watchRepositories")
      return Response.json({ code: "failed", reason: "raw words" }, { status: 500 });
    const line = { type: "value", value: watched[name] };
    return new Response(
      new ReadableStream({ start: (c) => c.enqueue(new TextEncoder().encode(`${JSON.stringify(line)}\n`)) }),
    );
  }
  if (pathname.endsWith("/stream/open")) return lines(updates);
  if (pathname.endsWith("/worktrees/watchSetup")) return lines(setup ? [{ type: "value", value: setup }] : []);
  if (pathname.endsWith("/worktrees/cancelSetup")) {
    cancelled.push((JSON.parse(String(init?.body)) as { args: unknown }).args);
    return Response.json({ result: true });
  }
  if (pathname.endsWith("/projects/addableToWorktree")) return Response.json({ result: addable });
  if (pathname.endsWith("/projects/addToWorktree")) {
    const { args } = JSON.parse(String(init?.body)) as { args: [string, string] };
    addCalls.push(args);
    if (addFails) return Response.json({ code: "failed", reason: "raw words" }, { status: 500 });
    addable = addable.filter(({ path }) => path !== args[1]);
    return Response.json({ result: null });
  }
  if (pathname.endsWith("/diagnostics/read")) return Response.json({ result: { computer: { ...computer, ...load } } });
  if (pathname.endsWith("/project-actions/list")) return Response.json([]);
  if (pathname.endsWith("/turns/recovery"))
    return Response.json({ result: { resumable: false, retryTurnId: null, queueHeld: false, connected } });
  if (pathname.endsWith("/turns/disconnect")) {
    disconnected.push((JSON.parse(String(init?.body)) as { args: unknown }).args);
    if (disconnectFails) return Response.json({ code: "failed", reason: "raw words" }, { status: 500 });
    connected = false;
    return Response.json({ result: null });
  }
  if (pathname.endsWith("/threads/family"))
    return family ? Response.json({ result: family }) : Response.json({ code: "failed", reason: "raw words" }, { status: 500 });
  if (pathname.endsWith("/usage/limits"))
    return Response.json({
      result: [
        { account: "claudeAgent", kind: "session", label: "raw", modelIds: null, usedPercent: 40, resetsAt: null },
        { account: "codex", kind: "weekly", label: "raw", modelIds: null, usedPercent: 90, resetsAt: null },
      ],
    });
  if (pathname.endsWith("/pullReviews/summary")) {
    summaries.push((JSON.parse(String(init?.body)) as { args: unknown }).args);
    return Response.json({ result: { repository: "o/r", number: 9, title: "From the branch", state: "merged" } });
  }
  if (pathname.endsWith("/usage/context")) return Response.json({ result: { usedTokens: 50_000, contextWindow: 200_000 } });
  return Response.json({ result: [] });
}) as typeof fetch;

const { createRoot } = await import("react-dom/client");
const { AppRouterContext } = await import("next/dist/shared/lib/app-router-context.shared-runtime");
const { formatMsg, msg } = await import("@/shared/lib/messages");
const { LocaleProvider } = await import("@/shared/providers");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { knownEngineChats, noteEngineChat } = await import("@/features/local-engine/chats");
const { PANE_TAB_OPEN_EVENT } = await import("@/features/artifacts/tabs/registry");
const { readDevicePrefs, setDevicePrefs } = await import("@/shared/lib/device-prefs");
const { resetLayoutHintsForTests } = await import("@/shared/lib/layout-hint");
const { detailsTab, useTakesDetails } = await import("../index");

const opened: Array<{ kind: string; ref: string | null }> = [];
window.addEventListener(PANE_TAB_OPEN_EVENT, (event) =>
  opened.push((event as CustomEvent<{ kind: string; ref: string | null }>).detail),
);
const roots = new Set<ReturnType<typeof createRoot>>();
beforeEach(() => {
  watched = FULL;
  family = FAMILY;
  gitFails = false;
  updates = [];
  setup = null;
  load = {};
  cancelled = [];
  addable = [];
  addFails = false;
  addCalls = [];
  delete window.skynetDesktop;
  followed = [];
  summaries = [];
  opened.length = 0;
  localStorage.clear();
  resetLayoutHintsForTests();
  setDevicePrefs({ chatDetails: "" });
  noteEngineChat(chat({}));
});
afterEach(async () => {
  for (const root of roots) await React.act(async () => root.unmount());
  roots.clear();
  document.body.replaceChildren();
});
after(() => dom.window.close());

const wait = (ms = 80) => React.act(() => new Promise<void>((r) => setTimeout(r, ms)));
const text = () => document.body.textContent ?? "";
const sections = () => [...document.querySelectorAll("[data-details-section]")].map((each) => each.getAttribute("data-details-section"));
const section = (id: string) => document.querySelector<HTMLElement>(`[data-details-section="${id}"]`);
const press = async (element: Element | null | undefined) => {
  assert.ok(element, text());
  await React.act(async () => (element as HTMLElement).click());
  await wait(20);
};
const named = (label: string) => document.querySelector(`[aria-label="${label}"]`);
const { Body } = detailsTab;

/** Shows the tab, and returns how to close or open its pane. */
async function mount(chatKey = "main", shown = true) {
  const root = createRoot(document.body.appendChild(document.createElement("div")));
  roots.add(root);
  const show = async (shown: boolean) => {
    await React.act(async () =>
      root.render(
        <LocaleProvider initialLocale="en">
          <AppRouterContext.Provider value={{ push() {}, prefetch() {} } as never}>
            <TooltipProvider>
              <Body ctx={{ chatKey, shown } as never} tab={{} as never} active />
            </TooltipProvider>
          </AppRouterContext.Provider>
        </LocaleProvider>,
      ),
    );
    await wait();
  };
  await show(shown);
  return show;
}

void test("the tab shows what belongs to this chat, and nothing of another chat", async () => {
  await mount();
  assert.deepEqual(sections(), ["workspace", "actions", "branch", "changes", "servers", "automations", "lineage", "sideChats"]);
  assert.match(section("workspace")!.textContent!, /\/code\/app/);
  assert.match(section("branch")!.textContent!, /feat\/details/);
  assert.match(section("branch")!.textContent!, new RegExp(formatMsg("local_engine.git.ahead", { count: 2 })));
  assert.match(section("branch")!.textContent!, /Add details/);
  assert.match(section("changes")!.textContent!, /\+7 -4/);
  assert.match(section("servers")!.textContent!, /vite/);
  assert.match(section("automations")!.textContent!, /Nightly check/);
  assert.doesNotMatch(text(), /other|Not mine/);
  assert.equal(section("servers")!.querySelector("a")!.getAttribute("href"), "http://localhost:5173/");
});

void test("a pull request and the changes open in their own tabs", async () => {
  await mount();
  await press([...section("branch")!.querySelectorAll("button")].at(-1));
  await press(section("changes")!.querySelector("button"));
  assert.deepEqual(opened.map(({ kind, ref }) => [kind, ref]), [["pull-request", pull], ["changes", null]]);
});

void test("a pull request opens on its web page when Settings says so", async () => {
  await mount();
  const pages: string[] = [];
  const { open } = dom.window;
  dom.window.open = ((url: string) => void pages.push(url)) as never;
  setDevicePrefs({ pullLinksInApp: false });
  try {
    await press([...section("branch")!.querySelectorAll("button")].at(-1));
  } finally {
    setDevicePrefs({ pullLinksInApp: true });
    dom.window.open = open;
  }
  assert.deepEqual(pages, [pull]);
  assert.deepEqual(opened, []);
});

void test("finished agents wait behind one row", async () => {
  await mount();
  assert.match(section("lineage")!.textContent!, /Origin/);
  assert.match(section("lineage")!.textContent!, /Check the docs/);
  assert.doesNotMatch(text(), /Old search/);
  await press([...section("lineage")!.querySelectorAll("[aria-expanded]")].at(-1));
  assert.match(text(), /Old search/);
});

void test("an open agent session can be disconnected, but not while the chat works", async () => {
  connected = true;
  disconnectFails = true;
  disconnected = [];
  family = { mergeBackInto: null, members: [] };
  const end = () =>
    [...document.querySelectorAll("button")].find((b) => b.textContent === msg("chat_details.disconnect_session"));
  try {
    await mount();
    await React.act(async () => noteEngineChat(chat({ status: "running" })));
    assert.equal(end()!.disabled, true);
    await React.act(async () => noteEngineChat(chat({})));
    await wait();
    await press(end());
    await wait();
    assert.deepEqual(disconnected, [["main"]]);
    assert.equal(end()!.disabled, false, "a refused call leaves the action");
    disconnectFails = false;
    await press(end());
    await wait();
    assert.equal(disconnected.length, 2);
    assert.equal(end(), undefined);
    assert.ok(!sections().includes("lineage"));
  } finally {
    connected = false;
    disconnectFails = false;
  }
});

void test("an empty chat shows its folder and no empty groups", async () => {
  watched = EMPTY;
  family = { mergeBackInto: null, members: [] };
  await mount();
  assert.deepEqual(sections(), ["workspace", "actions", "branch"]);
  assert.match(text(), new RegExp(msg("local_engine.git.no_repository")));
});

void test("the user hides, moves and resets the details, and the device keeps the choice", async () => {
  await mount();
  await press(named(msg("chat_details.choose" as never)));
  const item = (id: string) => document.querySelector(`[data-item="${id}"]`)!;
  await press(item("branch").querySelector('[role="switch"]'));
  await press(item("sideChats").querySelector("button"));
  assert.ok(!sections().includes("branch"));
  assert.deepEqual(sections().slice(-2), ["sideChats", "lineage"]);
  assert.notEqual(readDevicePrefs().chatDetails, "");
  await press([...document.querySelectorAll("button")].find((b) => b.textContent === msg("chat_details.reset" as never)));
  assert.equal(readDevicePrefs().chatDetails, "");
  assert.ok(sections().includes("branch"));
});

void test("usage and context show the numbers of the chat's own account when the user asks for them", async () => {
  await mount();
  await press(named(msg("chat_details.choose" as never)));
  for (const id of ["usage", "context"])
    await press(document.querySelector(`[data-item="${id}"] [role="switch"]`));
  await wait();
  assert.match(section("usage")!.textContent!, /40%/);
  assert.doesNotMatch(text(), /90%|raw/);
  assert.match(section("context")!.textContent!, /50K/);
  const bar = () => section("usage")!.querySelector('[role="progressbar"]')!.getAttribute("aria-valuenow");
  assert.equal(bar(), "40");
  React.act(() => setDevicePrefs({ usageLimitsAs: "left" }));
  assert.equal(bar(), "60");
  assert.ok(section("usage")!.textContent!.includes(formatMsg("localUsage.left", { percent: "60%" })));
  React.act(() => setDevicePrefs({ usageLimitsAs: "used" }));
});

void test("a failure says so without the engine's words, and reads again", async () => {
  gitFails = true;
  await mount();
  assert.match(text(), new RegExp(msg("nested_commit.failed_load")));
  assert.doesNotMatch(text(), /raw words/);
  gitFails = false;
  await press(named(msg("artifacts.retry")));
  await wait();
  assert.match(section("branch")!.textContent!, /feat\/details/);
});

void test("a chat that the engine does not hold has no details and asks nothing", async () => {
  await mount("web-chat");
  assert.equal(document.querySelector("[data-chat-details]"), null);
  assert.deepEqual(followed, []);
  assert.ok(knownEngineChats().every((each) => each.id !== "web-chat"));
  assert.equal(typeof useTakesDetails, "function");
});

void test("the to-do list shows the step in work, and all steps after a click", async () => {
  const frame = { event: "todo_update", data: { explanation: "", steps: [steps[0]], status: "running" } };
  updates = [
    { type: "snapshot", snapshot: { messages: [{ frames: [frame] }] } },
    { type: "frame", turnId: "r", sequence: 2, frame: { ...frame, data: { ...frame.data, steps } } },
  ];
  setDevicePrefs({ chatDetails: "tasks" });
  await mount();
  assert.match(section("tasks")!.textContent!, /Write the test.*1\/2/);
  assert.doesNotMatch(text(), /Read the code/);
  await press(section("tasks")!.querySelector("[aria-expanded]"));
  assert.match(text(), /Read the code1m 5s/);
  // The chat does not work now, so its open step does not count as running.
  assert.match(text(), new RegExp(msg("agent.cli.todo_status.stopped")));
});

void test("a chat without a to-do list has no empty group", async () => {
  updates = [{ type: "snapshot", snapshot: { messages: [] } }];
  setDevicePrefs({ chatDetails: "tasks" });
  await mount();
  assert.equal(section("tasks"), null);
});

void test("the computer's load shows only what the computer gives, and marks what is short", async () => {
  setDevicePrefs({ chatDetails: "machine" });
  await mount();
  const bars = [...section("machine")!.querySelectorAll('[role="progressbar"]')];
  assert.deepEqual(
    bars.map((bar) => [bar.getAttribute("aria-label"), bar.getAttribute("aria-valuenow")]),
    [
      [msg("diagnostics.cpu"), "42"],
      [msg("diagnostics.memory"), "75"],
    ],
  );
  assert.match(section("machine")!.textContent!, /42%.*12 GB \/ 16 GB/);
});

/** The text of the tooltip of the disk, without the marks that keep a number beside its unit. */
async function diskTooltip(over: Partial<ComputerLoad>): Promise<string> {
  load = over;
  setDevicePrefs({ chatDetails: "machine" });
  await mount();
  const row = section("machine")!.querySelector<HTMLElement>("[data-disk]");
  assert.equal(row?.tabIndex, 0);
  await React.act(async () => row!.focus());
  const text = document.querySelector('[data-slot="tooltip-content"]')?.textContent ?? "";
  return text.replace(/[\u2066-\u2069\u200e\u200f]/g, "");
}
const disk = (over: Partial<ComputerDisk>): ComputerDisk => ({
  mount: "/",
  label: null,
  freeBytes: 40 * GB,
  totalBytes: 100 * GB,
  storage: false,
  ...over,
});

void test("the disk names each disk, its use and the one that holds the data", async () => {
  const text = await diskTooltip({
    diskFreeBytes: 40 * GB,
    diskTotalBytes: 100 * GB,
    disks: [disk({ storage: true }), disk({ mount: "/Volumes/Work", label: "Work", freeBytes: 60 * GB })],
  });
  assert.match(text, /100 GB free across 2 disks.*100 GB \/ 200 GB used \(50%\)/);
  assert.match(text, /\/Skynet60 GB \/ 100 GB60%.*Work40 GB \/ 100 GB40%/);
  const bar = section("machine")!.querySelector("[data-disk] [role='progressbar']");
  assert.equal(bar?.getAttribute("aria-valuenow"), "60");
});

void test("one disk takes no list, and a disk that is almost full says what to do", async () => {
  const text = await diskTooltip({
    diskFreeBytes: 40 * GB,
    diskTotalBytes: 100 * GB,
    disks: [disk({ storage: true })],
    shortOf: ["disk"],
  });
  assert.match(text, /^Almost out of disk space · 40 GB freeAgents fail once the disk is full/);
  assert.match(text, /40 GB free of 100 GB60% used · 1 disk · \//);
  assert.doesNotMatch(text, /Skynet/);
});

void test("without the disk of the data, the row counts all disks together", async () => {
  const text = await diskTooltip({ disks: [disk({}), disk({ mount: "/b", freeBytes: 0 })], diskLow: true });
  assert.match(text, /^Running low on disk space/);
  const bar = section("machine")!.querySelector("[data-disk] [role='progressbar']");
  assert.equal(bar?.getAttribute("aria-valuenow"), "80");
});

void test("a running worktree setup can be stopped, and says when it stopped", async () => {
  setup = setupState({});
  await mount();
  const stop = [...section("workspace")!.querySelectorAll("button")].at(-1);
  assert.equal(stop?.textContent, msg("chat_details.stop_setup" as never));
  await press(stop);
  assert.deepEqual(cancelled, [["main"]]);
});

void test("a finished setup takes no room", async () => {
  setup = setupState({ phase: "done", stages: [stage("checkout", { status: "done" })] });
  await mount();
  assert.equal(section("workspace")!.querySelector("button"), null);
});

const stages = () =>
  [...section("workspace")!.querySelectorAll("[data-setup-stage]")].map((row) => [
    row.getAttribute("data-setup-stage"),
    row.getAttribute("data-setup-status"),
    row.textContent,
  ]);

void test("a running setup shows each stage, the percent of the checkout and the time", async () => {
  setup = setupState({
    startedAt: new Date(Date.now() - 65_000).toISOString(),
    stages: [
      stage("check-project", { status: "done", startedAt: at(0), endedAt: at(0.34) }),
      stage("fetch", { status: "done", startedAt: at(1), endedAt: at(4.4) }),
      stage("checkout", { status: "running", startedAt: new Date(Date.now() - 20_000).toISOString(), percent: 45 }),
      stage("submodules", { status: "skipped", detail: "none" }),
      stage("agent"),
    ],
  });
  await mount();
  assert.deepEqual(stages().slice(0, 2), [
    ["check-project", "done", `${msg("chat_details.setup.stage.check-project" as never)}${msg("chat_details.setup.status.done" as never)}340ms`],
    ["fetch", "done", `${msg("chat_details.setup.stage.fetch" as never)}${msg("chat_details.setup.status.done" as never)}3.4s`],
  ]);
  assert.match(stages()[2]![2]!, /45%2\ds$/);
  assert.doesNotMatch(stages()[3]![2]!, /none/);
  assert.equal(stages()[4]![1], "pending");
  assert.match(section("workspace")!.textContent!, /1m 5s/);
  assert.equal([...section("workspace")!.querySelectorAll("button")].at(-1)?.textContent, msg("chat_details.stop_setup" as never));
  // Without this, a screen reader says the time each second.
  assert.doesNotMatch(section("workspace")!.querySelector('[role="status"]')!.textContent!, /\d/);
});

void test("a closed pane does not read the computer, and reads it once when it opens", async (t) => {
  setDevicePrefs({ chatDetails: "machine" });
  const answer = globalThis.fetch;
  t.after(() => void (globalThis.fetch = answer));
  let reads = 0;
  globalThis.fetch = (input, init) => {
    if (String(input).endsWith("/diagnostics/read")) reads += 1;
    return answer(input, init);
  };
  const show = await mount();
  assert.equal(reads, 1);
  await show(false);
  assert.ok(section("machine"), "the last answer stays");
  await show(true);
  assert.equal(reads, 2);
});

void test("a closed pane does not count the time of a running setup", async (t) => {
  family = null;
  setup = setupState({ startedAt: new Date(Date.now() - 65_000).toISOString(), stages: [stage("agent")] });
  const clocks = new Set<unknown>();
  const { setInterval: start, clearInterval: stop } = globalThis;
  t.mock.method(globalThis, "setInterval", ((f: () => void, ms: number) => {
    const id = start(f, ms);
    if (ms === 1_000) clocks.add(id);
    return id;
  }) as never);
  t.mock.method(globalThis, "clearInterval", ((id: never) => {
    clocks.delete(id);
    stop(id);
  }) as never);
  const show = await mount();
  assert.equal(clocks.size, 1);
  await show(false);
  assert.equal(clocks.size, 0);
  const now = Date.now();
  t.mock.method(Date, "now", () => now + 120_000);
  await show(true);
  assert.equal(clocks.size, 1);
  assert.match(section("workspace")!.textContent!, /3m [5-9]s/, "the time is right at once");
});

void test("a running script shows its name and the end of its output", async () => {
  setup = setupState({
    scriptName: "Install",
    stages: [stage("setup-script", { status: "running", startedAt: at(0), tail: ["one", "two", "three", "four", "five"] })],
  });
  await mount();
  assert.match(stages()[0]![2]!, /^Install/);
  assert.equal(section("workspace")!.querySelector("pre")!.textContent, "two\nthree\nfour\nfive");
});

void test("a finished setup with a failed script stays, with the output but no raw error", async () => {
  setup = setupState({
    phase: "done",
    startedAt: at(0),
    endedAt: at(12),
    stages: [
      stage("checkout", { status: "done", startedAt: at(0), endedAt: at(2) }),
      stage("setup-script", { status: "failed", startedAt: at(2), endedAt: at(12), detail: "raw words", tail: ["npm: no"] }),
    ],
  });
  await mount();
  assert.ok(text().includes(msg("chat_details.setup.script_failed" as never)));
  assert.equal(section("workspace")!.querySelector("pre")!.textContent, "npm: no");
  assert.match(stages()[1]![2]!, /10s$/);
  assert.doesNotMatch(text(), /raw words/);
  assert.equal(section("workspace")!.querySelector("button"), null);
});

const rightClick = async (element: Element) => {
  const event = new dom.window.MouseEvent("contextmenu", { bubbles: true, cancelable: true, clientX: 30, clientY: 40 });
  await React.act(async () => void element.dispatchEvent(event));
  await wait(20);
  return event.defaultPrevented;
};

void test("a right-click opens the list of details, but a link keeps its own menu", async () => {
  await mount();
  assert.equal(await rightClick(section("servers")!.querySelector("a")!), false);
  assert.equal(document.querySelector("[data-item]"), null);
  assert.equal(await rightClick(section("branch")!), true);
  assert.ok(document.querySelector('[data-item="branch"]'));
});

void test("in the desktop app a right-click on the folder offers the apps that open it", async () => {
  const shown: unknown[] = [];
  window.skynetDesktop = {
    openInEditor: async (...args: unknown[]) => void shown.push(args),
    listEditors: async () => ({ editors: [{ id: "zed", label: "Zed" }], chosen: "zed" }),
    revealFolder: async (path: string) => (shown.push(path), true),
  } as never;
  await mount();
  await rightClick(section("workspace")!.querySelector("p")!);
  assert.equal(document.querySelector("[data-item]"), null);
  const rows = [...document.querySelectorAll<HTMLElement>('[role="menuitem"]')];
  assert.ok(rows.length >= 2, text());
  await press(rows.at(-1));
  assert.deepEqual(shown, ["/code/app"]);
});

for (const [device, offered] of [["Macintosh", true], ["Android", false]] as const)
  void test(`a paired browser on ${device} ${offered ? "offers VS Code" : "offers no editor"} for the folder`, async (t) => {
    const page = dom.window as unknown as { __APP_ENV__: unknown };
    const before = page.__APP_ENV__;
    const nav = Object.getOwnPropertyDescriptor(globalThis, "navigator")!;
    t.after(() => {
      page.__APP_ENV__ = before;
      Object.defineProperty(globalThis, "navigator", nav);
    });
    delete window.skynetDesktop;
    page.__APP_ENV__ = { ...(before as object), paired: true, pairedScopes: "orchestration:read" };
    Object.defineProperty(globalThis, "navigator", { configurable: true, value: { userAgent: device, maxTouchPoints: 0 } });
    await mount();
    assert.equal(section("openIn") !== null, offered);
    if (!offered) return;
    await rightClick(section("workspace")!.querySelector("p")!);
    const rows = [...document.querySelectorAll('[role="menuitem"]')].map((row) => row.textContent);
    assert.deepEqual(rows, ["Open in VS Code"]);
  });

const openMenu = async (label: string) => {
  const trigger = [...document.querySelectorAll("button")].find((each) => each.textContent === label);
  assert.ok(trigger, text());
  await React.act(async () => {
    trigger.dispatchEvent(new dom.window.MouseEvent("pointerdown", { bubbles: true, button: 0 }));
  });
  await wait(20);
};
const menuItem = (name: string) =>
  [...document.querySelectorAll('[role="menuitem"]')].find((each) => each.textContent === name);

void test("a chat's worktree gets one more of the project's repositories", async () => {
  addable = [
    { name: "api", path: "/code/api" },
    { name: "docs", path: "/code/docs" },
  ];
  await mount();
  await openMenu("Add a repository");
  await press(menuItem("api"));
  assert.deepEqual(addCalls, [["main", "/code/api"]]);
  await openMenu("Add a repository");
  assert.equal(menuItem("api"), undefined);
  assert.ok(menuItem("docs"));
});

void test("a repository that cannot be added stays in the list, without the engine's words", async () => {
  addable = [{ name: "api", path: "/code/api" }];
  addFails = true;
  await mount();
  await openMenu("Add a repository");
  await press(menuItem("api"));
  assert.doesNotMatch(text(), /raw words/);
  await openMenu("Add a repository");
  assert.ok(menuItem("api"));
});

void test("a hidden pane does not count the seconds of a running agent", async (t) => {
  const clocks: number[] = [];
  const start = globalThis.setInterval;
  t.mock.method(globalThis, "setInterval", ((f: () => void, ms: number) => {
    if (ms === 1_000) clocks.push(ms);
    return start(f, ms);
  }) as never);
  await mount("main", false);
  assert.match(section("lineage")!.textContent!, /Check the docs/);
  assert.equal(clocks.length, 0);
  await mount();
  assert.ok(clocks.length > 0);
});

void test("a chat without a link shows the pull request of its branch, and a link takes its place", async () => {
  const url = "https://example.test/o/r/pull/9";
  watched = EMPTY;
  noteEngineChat(chat({ branchPull: url }));
  await mount();
  assert.deepEqual(summaries, [[url, "main"]]);
  assert.match(section("branch")!.textContent!, /From the branch/);
  assert.match(section("branch")!.textContent!, new RegExp(msg("local_engine.pulls.merged")));
  await React.act(async () => noteEngineChat(chat({})));
  assert.doesNotMatch(text(), /From the branch/);
});
