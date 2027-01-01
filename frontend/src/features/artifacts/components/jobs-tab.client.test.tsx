/*
 * The Tasks tab (SKY-1069, SKY-1154) in jsdom. node --test cannot load .tsx, so a
 * jiti child runs it. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, it, mock } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { show } from "@/shared/ui/agent/__fixtures__/written";
import { act } from "react";

import type { ArtifactJob } from "../lib/api";

// The billing feature reaches a skeleton stylesheet, which Node cannot load.
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.endsWith(".css")) return { shortCircuit: true, url: "data:text/javascript," };
    return nextResolve(specifier, context);
  },
});

const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "https://example.test/" });
// The hooks call window.setInterval; it goes through the global one so the mock clock drives it.
dom.window.setInterval = ((f: () => void, ms?: number) => globalThis.setInterval(f, ms)) as unknown as typeof dom.window.setInterval;
dom.window.clearInterval = ((id: number) => globalThis.clearInterval(id)) as unknown as typeof dom.window.clearInterval;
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
  IS_REACT_ACT_ENVIRONMENT: true,
  requestAnimationFrame: (f: () => void) => setTimeout(f, 0),
  fetch: (url: string, init?: RequestInit) => route(String(url), init ?? {}),
});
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
Object.assign(globalThis, { matchMedia });
// jsdom reports a hidden document by default; the tab reads only a visible one.
Object.defineProperty(dom.window.document, "hidden", { configurable: true, get: () => false });
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });

type Job = Record<string, unknown>;
const job = (id: string, over: Job = {}): Job => ({
  id,
  artifact_id: "a1",
  kind: "script",
  title: `job ${id}`,
  status: "running",
  reason: null,
  network: false,
  max_seconds: 600,
  progress: null,
  summary: null,
  cost_cents: null,
  created_at: "2026-11-01T10:00:00Z",
  updated_at: "2026-11-01T10:00:00Z",
  ...over,
});
const run = (id: string, over: Job = {}): Job => ({
  id,
  name: `run ${id}`,
  status: "running",
  message: null,
  created_at: "2026-11-01T10:00:00Z",
  ...over,
});

let jobs: Job[] = [];
let runs: Job[] = [];
let calls: Array<{ url: string; method: string; body?: string }> = [];
let messageStatus = 200;
let messageGate = Promise.resolve();
// The library reads stay pending unless a test sets this; a failed read answers 500.
let libraryReads: "pending" | "ok" | "fail" = "pending";
let listsFail = false;
// Only the workspace artifacts read fails; the library and shares reads follow libraryReads.
let artifactsFail = false;
let output = { text: "", offset: 0, next_offset: 0, total: 0 };
let outputRead: "ok" | "pending" | "fail" = "ok";
let outputGate: Promise<void> | null = null;
async function route(url: string, init: RequestInit): Promise<Response> {
  const method = init.method ?? "GET";
  calls.push({ url, method, body: typeof init.body === "string" ? init.body : undefined });
  const path = new URL(url, "https://example.test").pathname;
  const fail = () => Response.json({ code: "internal" }, { status: 500 });
  if (artifactsFail && /\/artifacts$/.test(path) && !path.includes("/conversations/")) return fail();
  if (/\/(artifact-library|artifact-library\/shares\/received|artifacts)$/.test(path) && !path.includes("/conversations/")) {
    if (libraryReads === "ok") return Response.json([]);
    if (libraryReads === "fail") return fail();
  }
  if (listsFail && /\/artifact-jobs(\/runs)?$/.test(path)) return fail();
  if (path.endsWith("/artifact-jobs/runs")) return Response.json(runs);
  if (path.endsWith("/artifact-jobs")) return Response.json(jobs);
  if (path.endsWith("/stop")) return Response.json(job("j1", { status: "stopped" }));
  if (path.endsWith("/cancel")) return Response.json({ optimization_id: "r1", status: "cancelled" });
  if (path.endsWith("/messages")) await messageGate;
  if (path.endsWith("/messages"))
    return messageStatus === 200
      ? Response.json(job("j1", { kind: "agent" }))
      : Response.json({ code: "artifacts.jobs.not_messageable" }, { status: messageStatus });
  if (path.endsWith("/output") && outputGate) await outputGate;
  if (path.endsWith("/output") && outputRead === "pending") return new Promise<Response>(() => {});
  if (path.endsWith("/output") && outputRead === "fail") return fail();
  if (path.endsWith("/output")) return Response.json({ job_id: "j1", status: "running", ...output });
  const one = /\/artifact-jobs\/(j\w+)$/.exec(path);
  if (one?.[1]) return Response.json(jobs.find((j) => j.id === one[1]) ?? job(one[1]));
  return new Promise<Response>(() => {});
}
const lists = () => calls.filter((c) => /\/artifact-jobs(\/runs)?\?/.test(c.url)).length;

after(() => dom.window.close());
afterEach(() => {
  window.localStorage.clear();
  jobs = [];
  runs = [];
  calls = [];
  messageStatus = 200;
  libraryReads = "pending";
  listsFail = false;
  artifactsFail = false;
  output = { text: "", offset: 0, next_offset: 0, total: 0 };
  outputRead = "ok";
  mock.timers.reset();
});

const { createRoot } = await import("react-dom/client");
const { PaneHost } = await import("./PaneHost");
const { openPaneTab } = await import("../tabs/registry");
const { JobsTab, jobReasonLabel } = await import("./JobsTab");
const { expectedWait } = await import("@/shared/lib/wait-estimate");
const { rememberLayout } = await import("@/shared/lib/layout-hint");
const {
  endedSince,
  filterTasks,
  isActiveJob,
  orderItems,
  sortTasks,
  taskItems,
  ARTIFACT_JOBS_CHANGED_EVENT,
  JOBS_IDLE_POLL_MS,
  JOBS_POLL_MS,
  TASK_SORT_KEY,
} = await import("../hooks/use-artifact-jobs");
const { useUiLibrary, CONVERSATIONS_CHANGED_EVENT } = await import("../hooks/use-artifacts");
const { ArtifactJobCard } = await import("../../agent-panel/components/ArtifactJobCard");
const { formatMsg, msg } = await import("@/shared/lib/messages");
const { getActiveIntlLocale } = await import("@/shared/lib/runtime-locale");

const CHANGES = "changes-pane";
const flush = () => act(async () => new Promise<void>((r) => setTimeout(r, 0)));

async function mount(node: React.ReactNode) {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  await act(async () => root.render(node));
  await flush();
  await flush();
  // Tabs open on request, as in Codex: open the Tasks tab, then open an Overview tab.
  if (openPaneTab({ kind: "tasks", ref: null, preview: false })) {
    await flush();
    await act(async () => host.querySelector<HTMLButtonElement>(`[aria-label="${msg("artifacts.new_tab")}"]`)?.click());
    await flush();
  }
  return {
    host,
    render: (next: React.ReactNode) => act(async () => root.render(next)),
    unmount: async () => {
      await act(async () => root.unmount());
      host.remove();
    },
  };
}

const tabButton = (host: HTMLElement) =>
  [...host.querySelectorAll<HTMLButtonElement>('[role="group"] button')].find((b) =>
    b.textContent?.startsWith(msg("artifacts.jobs_tab.label")),
  );

// Open or focus a tab, as the Overview tab or the agent does.
// Hidden tabs stay mounted in <Activity>, as in Codex: React hides them with display none.
const onScreen = (host: ParentNode, selector: string) =>
  [...host.querySelectorAll<HTMLElement>(selector)].find((el) => !el.closest("[style*=\"display: none\"]")) ?? null;

const openKind = async (kind: "tasks" | "optimizations" | "library") => {
  await act(async () => openPaneTab({ kind, ref: null, preview: false }));
  await flush();
};

const rowIds = (host: HTMLElement) =>
  [...host.querySelectorAll<HTMLElement>("[data-job], [data-run]")].map((e) =>
    e.dataset.job ? `job:${e.dataset.job}` : `run:${e.dataset.run}`,
  );

const MENU_ITEMS = '[role="menuitem"], [role="menuitemradio"]';

async function openMenu(trigger: HTMLElement) {
  await act(async () => {
    trigger.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
  });
  return [...document.querySelectorAll<HTMLElement>(MENU_ITEMS)].map((i) => i.textContent ?? "");
}

async function closeMenu() {
  await act(async () => {
    document.activeElement?.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
  });
  // The closed menu gives focus back to its button in a timer. If that timer runs while the next
  // menu is open, the next Escape does not close that menu.
  await flush();
}

async function chooseItem(label: string) {
  const item = [...document.querySelectorAll<HTMLElement>(MENU_ITEMS)].find((i) => i.textContent === label);
  assert.ok(item, `menu item ${label}`);
  await act(async () => item.click());
  await flush();
}

void it("orders active items first, then newest first, and keeps ended items", () => {
  const items = [
    job("old-done", { status: "completed", created_at: "2026-11-01T09:00:00Z" }),
    job("new-done", { status: "failed", created_at: "2026-11-01T12:00:00Z" }),
    job("old-run", { created_at: "2026-11-01T08:00:00Z" }),
    job("new-run", { status: "queued", created_at: "2026-11-01T11:00:00Z" }),
  ] as unknown as ArtifactJob[];
  const ids = orderItems(items, isActiveJob).map((j) => j.id);
  assert.deepEqual(ids, ["new-run", "old-run", "new-done", "old-done"]);
});

void it("finds an item that ended since the last read", () => {
  assert.equal(endedSince(new Set(["a"]), [{ id: "a", active: false }]), true);
  assert.equal(endedSince(new Set(["a"]), [{ id: "a", active: true }]), false);
  assert.equal(endedSince(new Set(), [{ id: "b", active: false }]), false);
});

void it("opens the Tasks tab on request; with no chat it lists nothing", async () => {
  const empty = await mount(<PaneHost changes={<p>{CHANGES}</p>} conversationId="c1" />);
  assert.ok(tabButton(empty.host));
  await empty.unmount();

  jobs = [job("j1")];
  calls = [];
  const noChat = await mount(<PaneHost changes={<p>{CHANGES}</p>} />);
  assert.ok(tabButton(noChat.host));
  assert.equal(lists(), 0);
  // A pane with no chat reads nothing, so it shows the empty state, not an endless loading line.
  await openKind("tasks");
  assert.equal(noChat.host.querySelector("[data-loading]"), null);
  assert.equal(noChat.host.querySelector("[data-empty] p")?.textContent, formatMsg("artifacts.tab_empty", { tab: msg("artifacts.jobs_tab.label") }));
  await noChat.unmount();
});

void it("lists the chat's jobs in Tasks and its runs in Optimizations, each with a kind chip and running count", async () => {
  jobs = [job("j1", { created_at: "2026-11-01T09:00:00Z" }), job("j2", { status: "completed" })];
  runs = [run("r1", { status: "success", created_at: "2026-11-01T11:00:00Z" })];
  const view = await mount(<PaneHost changes={<p>{CHANGES}</p>} conversationId="c1" />);
  assert.ok(calls.some((c) => c.url.includes("/artifact-jobs?conversation_id=c1")));
  assert.ok(calls.some((c) => c.url.includes("/artifact-jobs/runs?conversation_id=c1")));
  const tab = tabButton(view.host);
  assert.equal(tab?.textContent, formatMsg("artifacts.jobs_tab.label_running", { count: 1 }));
  await act(async () => tab!.click());
  assert.equal(tab!.getAttribute("aria-current"), "true");
  // Tasks lists jobs only, active first; the tab has no kind filter.
  assert.deepEqual(rowIds(view.host), ["job:j1", "job:j2"]);
  assert.equal(view.host.querySelector("[data-filter]"), null);
  const chip = (sel: string) => onScreen(view.host, `${sel} [data-kind-chip]`)?.textContent;
  assert.equal(chip('[data-job="j1"]'), msg("artifacts.jobs_tab.chip.job"));
  // Only an agent job takes a message, so each job row also says Agent or Script.
  assert.equal(view.host.querySelector('[data-job="j1"] [data-job-kind]')?.textContent, msg("artifacts.jobs_tab.chip.script"));
  // A job's title opens the job's details.
  await act(async () => view.host.querySelector<HTMLButtonElement>('[data-job="j1"] button')!.click());
  await flush();
  assert.equal(view.host.querySelector("h3")?.textContent, "job j1");

  // The Optimizations tab lists the runs; a run's title opens its detail.
  await openKind("optimizations");
  const runRows = [...view.host.querySelectorAll<HTMLElement>("[data-run]")].filter(
    (e) => !e.closest('[style*="display: none"]'),
  );
  assert.deepEqual(
    runRows.map((e) => e.dataset.run),
    ["r1"],
  );
  assert.equal(onScreen(view.host, "[data-job]"), null);
  assert.equal(chip('[data-run="r1"]'), msg("artifacts.jobs_tab.chip.optimization"));
  assert.equal(view.host.querySelector('[data-run="r1"] [data-job-kind]'), null);
  assert.equal(view.host.querySelector('[data-run="r1"] a')?.getAttribute("href"), "/optimizations/r1");
  await view.unmount();
});

void it("counts only running runs on the Optimizations tab, and says so when it has none", async () => {
  jobs = [job("j1")];
  runs = [run("r1"), run("r2", { status: "success" })];
  const view = await mount(<PaneHost changes={<p>{CHANGES}</p>} conversationId="c1" />);
  await openKind("optimizations");
  const label = [...view.host.querySelectorAll<HTMLButtonElement>('[role="group"] button')].find((b) =>
    b.textContent?.startsWith(msg("artifacts.optimizations_tab.label")),
  );
  assert.equal(label?.textContent, formatMsg("artifacts.optimizations_tab.label_running", { count: 1 }));

  runs = [];
  await act(async () => window.dispatchEvent(new Event(ARTIFACT_JOBS_CHANGED_EVENT)));
  await flush();
  assert.equal(
    onScreen(view.host, "[data-empty] p")?.textContent,
    formatMsg("artifacts.tab_empty", { tab: msg("artifacts.optimizations_tab.label") }),
  );
  await view.unmount();
});

void it("sorts by each option, and the browser keeps the choice", () => {
  const items = taskItems(
    [
      job("old-done", { status: "completed", cost_cents: 50, created_at: "2026-11-01T09:00:00Z" }),
      job("new-run", { cost_cents: 10, created_at: "2026-11-01T12:00:00Z" }),
      job("free", { status: "failed", cost_cents: null, created_at: "2026-11-01T08:00:00Z" }),
    ] as unknown as ArtifactJob[],
    [run("r-mid", { status: "success", created_at: "2026-11-01T10:00:00Z" })] as never,
  );
  const ids = (sort: "active" | "newest" | "oldest" | "cost") => sortTasks(items, sort).map((i) => i.id);
  assert.deepEqual(ids("active"), ["new-run", "r-mid", "old-done", "free"]);
  assert.deepEqual(ids("newest"), ["new-run", "r-mid", "old-done", "free"]);
  assert.deepEqual(ids("oldest"), ["free", "old-done", "r-mid", "new-run"]);
  // Unknown costs (a run, a job with no cost) sort last, newest first.
  assert.deepEqual(ids("cost"), ["old-done", "new-run", "r-mid", "free"]);
  assert.deepEqual(
    filterTasks(items, "jobs").map((i) => i.id),
    ["old-done", "new-run", "free"],
  );
});

void it("sorts from the header menu and saves the sort for this browser", async () => {
  jobs = [
    job("j-old", { status: "completed", created_at: "2026-11-01T08:00:00Z" }),
    job("j-new", { status: "completed", created_at: "2026-11-01T12:00:00Z" }),
  ];
  const view = await mount(<PaneHost changes={<p>{CHANGES}</p>} conversationId="c1" />);
  await openKind("tasks");
  assert.deepEqual(rowIds(view.host), ["job:j-new", "job:j-old"]);
  const labels = await openMenu(view.host.querySelector<HTMLElement>("[data-sort-menu]")!);
  assert.deepEqual(labels, [
    msg("artifacts.jobs_tab.sort.active"),
    msg("artifacts.jobs_tab.sort.newest"),
    msg("artifacts.jobs_tab.sort.oldest"),
    msg("artifacts.jobs_tab.sort.cost"),
  ]);
  const checked = [...document.querySelectorAll<HTMLElement>("[data-sort]")].map((i) => [
    i.getAttribute("role"),
    i.getAttribute("aria-checked"),
  ]);
  assert.deepEqual(checked, [
    ["menuitemradio", "true"],
    ["menuitemradio", "false"],
    ["menuitemradio", "false"],
    ["menuitemradio", "false"],
  ]);
  // Each sort shows its own icon at the start, and the chosen one a check at the end.
  const icons = [...document.querySelectorAll<HTMLElement>("[data-sort]")].map(
    (i) => i.querySelectorAll("svg").length,
  );
  assert.deepEqual(icons, [2, 2, 2, 2]);
  await chooseItem(msg("artifacts.jobs_tab.sort.oldest"));
  assert.deepEqual(rowIds(view.host), ["job:j-old", "job:j-new"]);
  assert.equal(window.localStorage.getItem(TASK_SORT_KEY), "oldest");
  await view.unmount();

  // A new pane in the same browser starts with the saved sort.
  const again = await mount(<PaneHost changes={<p>{CHANGES}</p>} conversationId="c1" />);
  await openKind("tasks");
  assert.deepEqual(rowIds(again.host), ["job:j-old", "job:j-new"]);
  assert.equal(again.host.querySelector("[data-sort-menu]")?.textContent, msg("artifacts.jobs_tab.sort.oldest"));
  await again.unmount();
});

void it("shows only one line for a chat with no tasks and for an empty library", async () => {
  libraryReads = "ok";
  const prompts: string[] = [];
  const view = await mount(
    <PaneHost changes={<p>{CHANGES}</p>} conversationId="c1" onSendError={(p) => prompts.push(show(p))} />,
  );
  await openKind("tasks");
  const empty = view.host.querySelector("[data-empty]");
  assert.equal(empty?.querySelector("p")?.textContent, formatMsg("artifacts.tab_empty", { tab: msg("artifacts.jobs_tab.label") }));
  assert.equal(view.host.querySelector("[data-sort-menu]"), null);
  assert.equal(empty!.querySelectorAll("button").length, 0, "an empty Tasks tab offers no ask");

  await openKind("library");
  const libraryEmpty = onScreen(view.host, "[data-empty]");
  assert.equal(
    libraryEmpty?.querySelector("p")?.textContent,
    formatMsg("artifacts.tab_empty", { tab: msg("artifacts.library.tab") }),
  );
  assert.equal(libraryEmpty!.querySelectorAll("button").length, 0, "an empty library offers no ask");
  assert.deepEqual(prompts, []);
  await view.unmount();
});

void it("shows a loading line until the lists load, and a Retry when a read fails", async () => {
  listsFail = true;
  const prompts: string[] = [];
  const view = await mount(
    <PaneHost changes={<p>{CHANGES}</p>} conversationId="c1" onSendError={(p) => prompts.push(show(p))} />,
  );
  const buttons = (el: Element | null) => [...(el?.querySelectorAll("button") ?? [])].map((b) => b.textContent);
  await openKind("tasks");
  assert.equal(view.host.querySelector("[data-empty]"), null, "a failed read is not an empty chat");
  const failed = view.host.querySelector("[data-load-error]");
  assert.equal(failed?.querySelector("p")?.textContent, msg("artifacts.jobs_tab.load_failed"));
  assert.deepEqual(buttons(failed), [msg("artifacts.retry")]);
  await openKind("optimizations");
  assert.equal(
    onScreen(view.host, "[data-load-error] p")?.textContent,
    msg("artifacts.optimizations_tab.load_failed"),
  );
  await openKind("tasks");
  listsFail = false;
  await act(async () => failed!.querySelector("button")!.click());
  await flush();
  assert.equal(view.host.querySelector("[data-empty] p")?.textContent, formatMsg("artifacts.tab_empty", { tab: msg("artifacts.jobs_tab.label") }));

  await openKind("library");
  assert.equal(onScreen(view.host, "[data-empty]"), null, "pending library reads are not an empty library");
  assert.equal(onScreen(view.host, "[data-loading]")?.textContent, msg("artifacts.loading"));
  libraryReads = "fail";
  await act(async () => window.dispatchEvent(new Event("focus")));
  await flush();
  const libraryFailed = onScreen(view.host, "[data-load-error]");
  assert.equal(libraryFailed?.querySelector("p")?.textContent, msg("artifacts.library.load_failed"));
  assert.deepEqual(buttons(libraryFailed), [msg("artifacts.retry")]);
  libraryReads = "ok";
  await act(async () => libraryFailed!.querySelector("button")!.click());
  await flush();
  assert.equal(
    onScreen(view.host, "[data-empty] p")?.textContent,
    formatMsg("artifacts.tab_empty", { tab: msg("artifacts.library.tab") }),
  );
  assert.deepEqual(prompts, [], "no read state sends a prompt");
  await view.unmount();
});

void it("shows a plain line for a hosted chat", async () => {
  libraryReads = "ok";
  const prompts: string[] = [];
  const view = await mount(
    <PaneHost changes={<p>{CHANGES}</p>} chatKey="hosted:h1" conversationId={null} onSendError={(p) => prompts.push(show(p))} />,
  );
  await openKind("tasks");
  // The pane cannot read a hosted chat's tasks, so the tab must not say the chat has none.
  assert.equal(view.host.querySelector("[data-hosted]")?.textContent, msg("artifacts.jobs_tab.hosted"));
  assert.equal(view.host.querySelector("[data-empty]"), null);
  await openKind("optimizations");
  assert.equal(onScreen(view.host, "[data-hosted]")?.textContent, msg("artifacts.optimizations_tab.hosted"));
  assert.deepEqual(prompts, []);
  await view.unmount();
});

void it("names each tab's list for its kind", async () => {
  const props = { detailId: null, onDetail: () => {}, onChanged: () => {}, loaded: true, error: false };
  const jobsView = await mount(<JobsTab only="jobs" jobs={[job("j1")] as never} runs={[]} {...props} />);
  assert.equal(jobsView.host.querySelector("ul")?.getAttribute("aria-label"), msg("artifacts.jobs_tab.list"));
  await jobsView.unmount();
  const runsView = await mount(<JobsTab only="optimizations" jobs={[]} runs={[run("r1")] as never} {...props} />);
  assert.equal(runsView.host.querySelector("ul")?.getAttribute("aria-label"), msg("artifacts.optimizations_tab.list"));
  await runsView.unmount();
});

void it("clears a library list's error when a later read of that list succeeds", async () => {
  libraryReads = "ok";
  artifactsFail = true;
  let state: { error: boolean; loaded: boolean } = { error: false, loaded: false };
  const Probe = () => {
    const lib = useUiLibrary();
    state = { error: lib.error, loaded: lib.loaded };
    return null;
  };
  const view = await mount(<Probe />);
  assert.deepEqual(state, { error: true, loaded: false });
  artifactsFail = false;
  // This event reads only the artifacts list again.
  await act(async () => window.dispatchEvent(new Event(CONVERSATIONS_CHANGED_EVENT)));
  await flush();
  assert.deepEqual(state, { error: false, loaded: true });
  await view.unmount();
});

void it("shows a loading line, not the empty line, while the first read of a chat is pending", async () => {
  const view = await mount(
    <JobsTab only="jobs" jobs={[]} runs={[]} detailId={null} onDetail={() => {}} onChanged={() => {}} loaded={false} error={false} />,
  );
  assert.equal(view.host.querySelector("[data-empty]"), null);
  assert.equal(view.host.querySelector("[data-loading]")?.textContent, msg("artifacts.loading"));
  assert.equal(view.host.querySelectorAll("button").length, 0);
  await view.unmount();
});

void it("draws the bones of the empty state while a list that was empty loads", async () => {
  rememberLayout("artifacts-tab:jobs", 0);
  const view = await mount(
    <JobsTab only="jobs" jobs={[]} runs={[]} detailId={null} onDetail={() => {}} onChanged={() => {}} loaded={false} error={false} />,
  );
  assert.equal(view.host.querySelector("[data-empty]"), null, "it does not say that the chat is empty");
  const bones = view.host.querySelector('[role="status"] > [aria-hidden="true"]');
  assert.ok(bones, "the area is not blank");
  assert.equal(bones.querySelector("p")?.textContent, formatMsg("artifacts.tab_empty", { tab: msg("artifacts.jobs_tab.label") }));
  await view.unmount();
});

void it("keeps job actions and run actions in separate menus", async () => {
  jobs = [job("j1", { kind: "agent" }), job("j2")];
  runs = [run("r1")];
  const view = await mount(<PaneHost changes={<p>{CHANGES}</p>} conversationId="c1" />);
  await openKind("tasks");
  const trigger = (sel: string) => onScreen(view.host, `${sel} [aria-haspopup="menu"]`) ?? assert.fail(`menu of ${sel}`);

  const agentItems = await openMenu(trigger('[data-job="j1"]'));
  assert.deepEqual(agentItems, [msg("artifacts.jobs_tab.details"), msg("artifacts.job.stop"), msg("artifacts.jobs_tab.message")]);
  await closeMenu();
  // A script job takes no message.
  const scriptItems = await openMenu(trigger('[data-job="j2"]'));
  assert.deepEqual(scriptItems, [msg("artifacts.jobs_tab.details"), msg("artifacts.job.stop")]);
  await closeMenu();
  // Runs live in the Optimizations tab.
  await openKind("optimizations");
  const runItems = await openMenu(trigger('[data-run="r1"]'));
  assert.deepEqual(runItems, [msg("artifacts.jobs_tab.open_run"), msg("artifacts.jobs_tab.stop_run")]);
  const open = document.querySelector<HTMLAnchorElement>('[role="menuitem"][href]');
  assert.equal(open?.getAttribute("href"), "/optimizations/r1");
  await chooseItem(msg("artifacts.jobs_tab.stop_run"));
  assert.ok(calls.some((c) => c.method === "POST" && c.url.endsWith("/optimizations/r1/cancel")));
  assert.ok(!calls.some((c) => c.url.includes("/artifact-jobs/r1")));
  await view.unmount();
});

void it("stops a job from its menu and reads the lists again", async () => {
  jobs = [job("j1")];
  const view = await mount(<PaneHost changes={<p>{CHANGES}</p>} conversationId="c1" />);
  await openKind("tasks");
  await openMenu(view.host.querySelector<HTMLElement>('[data-job="j1"] [aria-haspopup="menu"]')!);
  const before = lists();
  await chooseItem(msg("artifacts.job.stop"));
  await flush();
  assert.ok(calls.some((c) => c.method === "POST" && c.url.endsWith("/artifact-jobs/j1/stop")));
  assert.ok(lists() > before);
  await view.unmount();
});

void it("a job's details take the focus, and Back gives it to the row at the old scroll place", async () => {
  jobs = [job("j1"), job("j2")];
  const view = await mount(<PaneHost changes={<p>{CHANGES}</p>} conversationId="c1" />);
  await openKind("tasks");
  const list = onScreen(view.host, "[data-list-scroll]")!;
  list.scrollTop = 40;
  await act(async () => list.dispatchEvent(new dom.window.Event("scroll")));
  const title = view.host.querySelector<HTMLButtonElement>('[data-opens="j2"]')!;
  title.focus();
  await act(async () => title.click());
  await flush();
  const back = view.host.querySelector<HTMLButtonElement>("[data-back]")!;
  assert.ok(document.activeElement === back);
  await act(async () => back.click());
  await flush();
  assert.equal((document.activeElement as HTMLElement).dataset.opens, "j2");
  assert.equal(onScreen(view.host, "[data-list-scroll]")!.scrollTop, 40);

  // A detail that opens while the user writes elsewhere leaves the focus there.
  const field = document.createElement("input");
  document.body.append(field);
  field.focus();
  await act(async () => view.host.querySelector<HTMLButtonElement>('[data-opens="j1"]')!.click());
  await flush();
  assert.ok(view.host.querySelector("[data-back]"));
  assert.ok(document.activeElement === field);
  field.remove();
  await view.unmount();
});

void it("sends a message to a running agent job and shows the 409 refusal", async () => {
  const agent = job("j1", { kind: "agent" }) as never;
  const view = await mount(<JobsTab only="jobs" jobs={[agent]} runs={[]} detailId={null} onDetail={() => {}} onChanged={() => {}} loaded error={false} />);
  await openMenu(view.host.querySelector<HTMLElement>('[data-job] [aria-haspopup="menu"]')!);
  await chooseItem(msg("artifacts.jobs_tab.message"));
  const input = view.host.querySelector<HTMLInputElement>("form input")!;
  const type = async (text: string) => {
    await act(async () => {
      const set = Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!;
      set.call(input, text);
      input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    });
  };
  const submit = async () => {
    await act(async () => {
      view.host.querySelector("form")!.dispatchEvent(new dom.window.Event("submit", { bubbles: true, cancelable: true }));
    });
    await flush();
  };
  await type("use the second file");
  await submit();
  const sent = calls.find((c) => c.url.endsWith("/artifact-jobs/j1/messages"));
  assert.equal(sent?.body, JSON.stringify({ text: "use the second file" }));
  assert.equal(view.host.querySelector('[role="status"]')?.textContent, msg("artifacts.jobs_tab.message_sent"));

  // The next message, written while this one goes out, stays in the field.
  let deliver = () => {};
  messageGate = new Promise((resolve) => (deliver = resolve));
  await type("one more");
  await submit();
  assert.equal(view.host.querySelector("form button")?.getAttribute("aria-busy"), "true");
  await type("the next one");
  await act(async () => deliver());
  await flush();
  assert.equal(input.value, "the next one");
  assert.equal(view.host.querySelector("form button")?.getAttribute("aria-busy"), null);

  messageStatus = 409;
  await type("again");
  await submit();
  assert.equal(view.host.querySelector('[role="alert"]')?.textContent, msg("artifacts.jobs_tab.not_messageable"));
  await view.unmount();
});

void it("polls fast only while an item is active, and not in a hidden browser tab", async () => {
  mock.timers.enable({ apis: ["setInterval"] });
  jobs = [job("j1")];
  const view = await mount(<PaneHost changes={<p>{CHANGES}</p>} conversationId="c1" />);
  const first = lists();
  await act(async () => mock.timers.tick(JOBS_POLL_MS));
  await flush();
  assert.equal(lists(), first + 2);

  Object.defineProperty(document, "hidden", { configurable: true, get: () => true });
  await act(async () => mock.timers.tick(JOBS_POLL_MS));
  await flush();
  assert.equal(lists(), first + 2);
  Object.defineProperty(document, "hidden", { configurable: true, get: () => false });

  // The job ends, and the tab is not selected, so the tab shows the end dot.
  jobs = [job("j1", { status: "completed" })];
  await act(async () => mock.timers.tick(JOBS_POLL_MS));
  await flush();
  const settled = lists();
  assert.ok(view.host.querySelector("[data-ended-dot]"));
  await act(async () => mock.timers.tick(JOBS_POLL_MS * 3));
  await flush();
  assert.equal(lists(), settled);

  // Selecting the tab clears the dot.
  await openKind("tasks");
  assert.equal(view.host.querySelector("[data-ended-dot]"), null);
  await view.unmount();
});

void it("reads no jobs while the host closes the pane, and reads them once when it opens", async () => {
  mock.timers.enable({ apis: ["setInterval"] });
  jobs = [job("j1")];
  const pane = (shown: boolean) => <PaneHost changes={<p>{CHANGES}</p>} conversationId="c1" shown={shown} />;
  const view = await mount(pane(true));
  try {
    await view.render(pane(false));
    await flush();
    const closed = lists();
    jobs = [job("j1", { status: "completed" })];
    await act(async () => mock.timers.tick(JOBS_IDLE_POLL_MS * 2));
    await act(async () => document.dispatchEvent(new dom.window.Event("visibilitychange")));
    await flush();
    assert.equal(lists(), closed);

    await view.render(pane(true));
    await flush();
    assert.equal(lists(), closed + 2);
    assert.ok(view.host.querySelector("[data-ended-dot]"), "the job that ended meanwhile has its dot");
  } finally {
    await view.unmount();
  }
});

void it("reads no output while the pane is closed, and reads the new lines once when it opens", async () => {
  mock.timers.enable({ apis: ["setInterval"] });
  output = { text: "first\n", offset: 0, next_offset: 6, total: 6 };
  const tab = (visible: boolean) => (
    <JobsTab
      only="jobs"
      jobs={[job("j1")] as never}
      runs={[]}
      detailId="j1"
      onDetail={() => {}}
      onChanged={() => {}}
      loaded
      error={false}
      visible={visible}
    />
  );
  const reads = () => calls.filter((c) => c.url.includes("/output")).length;
  const view = await mount(tab(true));
  try {
    assert.equal(reads(), 1);
    await act(async () => mock.timers.tick(4000));
    await flush();
    assert.equal(reads(), 2);
    await view.render(tab(false));
    await act(async () => mock.timers.tick(20_000));
    await flush();
    assert.equal(reads(), 2);
    output = { text: "last\n", offset: 6, next_offset: 11, total: 11 };
    await view.render(tab(true));
    await flush();
    assert.equal(reads(), 3);
    assert.match(view.host.querySelector("pre")?.textContent ?? "", /last/);
  } finally {
    await view.unmount();
  }
});

void it("puts the end dot on the tab that lists the item, and that tab clears it", async () => {
  mock.timers.enable({ apis: ["setInterval"] });
  jobs = [job("j1")];
  runs = [run("r1")];
  const view = await mount(<PaneHost changes={<p>{CHANGES}</p>} conversationId="c1" />);
  await openKind("optimizations");
  await openKind("tasks");
  const dot = (id: string) => view.host.querySelector(`[data-chip="${id}"] [data-ended-dot]`);

  // A run ends while the Tasks tab shows: the Optimizations tab gets the dot.
  runs = [run("r1", { status: "success" })];
  await act(async () => mock.timers.tick(JOBS_POLL_MS));
  await flush();
  assert.equal(dot("tasks"), null);
  assert.ok(dot("optimizations"));
  // The end dot uses the shared running color, as the Overview marks do.
  assert.match(dot("optimizations")?.className ?? "", /status-running/);
  await act(async () =>
    view.host.querySelector<HTMLButtonElement>(`[aria-label="${msg("artifacts.new_tab")}"]`)?.click(),
  );
  await flush();
  assert.equal(
    view.host.querySelector('[data-status="optimizations"]')?.textContent,
    msg("artifacts.optimizations_tab.ended"),
  );

  // Selecting the Optimizations tab clears its dot; a job that ends then marks the Tasks tab.
  await openKind("optimizations");
  assert.equal(dot("optimizations"), null);
  jobs = [job("j1", { status: "completed" })];
  await act(async () => mock.timers.tick(JOBS_POLL_MS));
  await flush();
  assert.ok(dot("tasks"));
  assert.equal(dot("optimizations"), null);
  await view.unmount();
});

void it("reads at a slow pace with nothing active, so a job that starts elsewhere shows", async () => {
  mock.timers.enable({ apis: ["setInterval"] });
  const view = await mount(<PaneHost changes={<p>{CHANGES}</p>} conversationId="c1" />);
  const first = lists();
  await act(async () => mock.timers.tick(JOBS_POLL_MS * 3));
  await flush();
  assert.equal(lists(), first);

  // An agent turn starts a job; the next slow read shows it, and the fast reads start.
  jobs = [job("j9")];
  await act(async () => mock.timers.tick(JOBS_IDLE_POLL_MS));
  await flush();
  await openKind("tasks");
  assert.ok(view.host.querySelector('[data-job="j9"]'));
  const shown = lists();
  await act(async () => mock.timers.tick(JOBS_POLL_MS));
  await flush();
  assert.equal(lists(), shown + 2);
  await view.unmount();
});

void it("reads a stopped job until its cost is final, and shows the final cost only then", async () => {
  mock.timers.enable({ apis: ["setInterval"] });
  const usd = (cents: number) =>
    new Intl.NumberFormat(getActiveIntlLocale(), { style: "currency", currency: "USD" }).format(cents / 100);
  jobs = [job("j1", { status: "stopped", cost_cents: 120, cost_final: false })];
  const view = await mount(<PaneHost changes={<p>{CHANGES}</p>} conversationId="c1" />);
  await openKind("tasks");
  const spans = () => [...view.host.querySelectorAll('[data-job="j1"] span')].map((e) => e.textContent);
  assert.ok(spans().includes(formatMsg("artifacts.job.cost", { amount: usd(120) })));
  assert.ok(!spans().includes(formatMsg("artifacts.job.cost_final", { amount: usd(120) })));

  // Billing settles the cost; the next read shows it as final.
  jobs = [job("j1", { status: "stopped", cost_cents: 150, cost_final: true })];
  await act(async () => mock.timers.tick(JOBS_POLL_MS));
  await flush();
  assert.ok(spans().includes(formatMsg("artifacts.job.cost_final", { amount: usd(150) })));
  assert.ok(!spans().includes(formatMsg("artifacts.job.cost", { amount: usd(150) })));

  // A final cost cannot change, so the tab stops reading.
  const settled = lists();
  await act(async () => mock.timers.tick(JOBS_POLL_MS * 3));
  await flush();
  assert.equal(lists(), settled);
  await view.unmount();
});

void it("a card asks the tab to read only for an active job at mount, and on each status change", async () => {
  mock.timers.enable({ apis: ["setInterval"] });
  let asked = 0;
  const count = () => (asked += 1);
  window.addEventListener(ARTIFACT_JOBS_CHANGED_EVENT, count);
  const card = (id: string, status: string) => {
    const call = { id: `t-${id}`, tool: "job_start", reason: "", status: "done", startedAt: 0, endedAt: 1 };
    return <ArtifactJobCard key={id} call={{ ...call, payload: { result: job(id, { status }) } } as never} />;
  };
  const ended = await mount(<>{["j1", "j2", "j3"].map((id) => card(id, "completed"))}</>);
  assert.equal(asked, 0);
  await ended.unmount();

  jobs = [job("j4")];
  const live = await mount(card("j4", "running"));
  await flush();
  assert.equal(asked, 1);
  jobs = [job("j4", { status: "completed" })];
  await act(async () => mock.timers.tick(JOBS_POLL_MS));
  await flush();
  assert.equal(asked, 2);
  window.removeEventListener(ARTIFACT_JOBS_CHANGED_EVENT, count);
  await live.unmount();
});

void it("opens the tab on a job from the card's Details button, with LTR output and the dropped notice", async () => {
  jobs = [job("j1", { status: "failed", reason: "exit_code", summary: "it broke" })];
  output = { text: "tail line\n", offset: 120, next_offset: 130, total: 130 };
  const call = {
    id: "t1",
    tool: "job_start",
    reason: "",
    status: "done",
    startedAt: 0,
    endedAt: 1,
    payload: { result: job("j1") },
  };
  const view = await mount(
    <>
      <PaneHost changes={<p>{CHANGES}</p>} conversationId="c1" />
      <ArtifactJobCard call={call as never} />
    </>,
  );
  const details = [...view.host.querySelectorAll<HTMLButtonElement>("button")].find(
    (b) => (b.getAttribute("aria-label") ?? b.textContent) === msg("artifacts.jobs_tab.details"),
  );
  assert.ok(details, "the card shows Details while a pane listens");
  await act(async () => details.click());
  await flush();
  await flush();
  assert.equal(tabButton(view.host)?.getAttribute("aria-current"), "true");
  const pre = view.host.querySelector("pre");
  assert.equal(pre?.getAttribute("dir"), "ltr");
  assert.equal(pre?.textContent, "tail line\n");
  assert.ok(calls.some((c) => c.url.includes("/artifact-jobs/j1/output?offset=0")));
  assert.equal(view.host.querySelector('[role="note"]')?.textContent, msg("artifacts.jobs_tab.output_dropped"));
  assert.ok(view.host.textContent?.includes(msg("artifacts.job.reason.exit_code")));
  assert.ok(view.host.textContent?.includes("it broke"));
  await view.unmount();

  // With no pane on screen the card has no Details button.
  const alone = await mount(<ArtifactJobCard call={call as never} />);
  assert.ok(
    ![...alone.host.querySelectorAll("button")].some((b) => (b.getAttribute("aria-label") ?? b.textContent) === msg("artifacts.jobs_tab.details")),
  );
  await alone.unmount();
});

void it("reads the output once more when the job ends, so the last lines and the new total show", async () => {
  output = { text: "line 1\n", offset: 0, next_offset: 7, total: 7 };
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  const show = (status: string) =>
    act(async () =>
      root.render(
        <JobsTab
          only="jobs"
          jobs={[job("j1", { status }) as never]}
          runs={[]}
          detailId="j1"
          onDetail={() => {}}
          onChanged={() => {}}
          loaded
          error={false}
        />,
      ),
    );
  await show("running");
  await flush();
  assert.equal(host.querySelector("pre")?.textContent, "line 1\n");
  const reads = () => calls.filter((c) => c.url.includes("/artifact-jobs/j1/output")).length;
  const before = reads();

  output = { text: "line 2\n", offset: 7, next_offset: 14, total: 20 };
  await show("completed");
  await flush();
  assert.equal(reads(), before + 1);
  assert.ok(calls.some((c) => c.url.includes("/artifact-jobs/j1/output?offset=7")));
  assert.equal(host.querySelector("pre")?.textContent, "line 1\nline 2\n");
  assert.ok(
    [...host.querySelectorAll("button")].some((b) => b.textContent === msg("artifacts.jobs_tab.load_more")),
    "Load more shows for the new total",
  );
  await act(async () => root.unmount());
  host.remove();
});

void it("shows the card's Details button only while the listening pane is not under a hidden ancestor", async () => {
  jobs = [job("j1")];
  const call = {
    id: "t1",
    tool: "job_start",
    reason: "",
    status: "done",
    startedAt: 0,
    endedAt: 1,
    payload: { result: job("j1") },
  };
  const view = await mount(
    <>
      <div data-step="hidden-step" hidden>
        <PaneHost changes={<p>{CHANGES}</p>} conversationId="c1" />
      </div>
      <ArtifactJobCard call={call as never} />
    </>,
  );
  const hasDetails = () =>
    [...view.host.querySelectorAll("button")].some((b) => (b.getAttribute("aria-label") ?? b.textContent) === msg("artifacts.jobs_tab.details"));
  assert.equal(hasDetails(), false, "a pane in a hidden step does not count");
  await act(async () => view.host.querySelector("[data-step]")!.removeAttribute("hidden"));
  await flush();
  assert.equal(hasDetails(), true, "the pane on screen counts");
  await act(async () => view.host.querySelector("[data-step]")!.setAttribute("hidden", ""));
  await flush();
  assert.equal(hasDetails(), false);
  await view.unmount();
});

void it("names the traffic limit and the lost traffic count as two different end reasons (SKY-1408)", () => {
  assert.equal(jobReasonLabel("sandbox_traffic"), msg("optimization.traffic_stop.used"));
  assert.equal(jobReasonLabel("sandbox_traffic_unmeasured"), msg("optimization.traffic_stop.unmeasured"));
  assert.notEqual(jobReasonLabel("sandbox_traffic"), jobReasonLabel("sandbox_traffic_unmeasured"));
});

void it("says that a job has no output only after a read, and a failed read offers a retry", async () => {
  const detail = (id: string) => (
    <JobsTab
      only="jobs"
      jobs={[job(id, { status: "completed" }) as never]}
      runs={[]}
      detailId={id}
      onDetail={() => {}}
      onChanged={() => {}}
      loaded
      error={false}
    />
  );
  outputRead = "pending";
  const waiting = await mount(detail("j1"));
  await flush();
  const loading = (host: HTMLElement) => !!host.querySelector('[aria-busy="true"] [role="status"]');
  assert.ok(loading(waiting.host));
  assert.ok(!waiting.host.textContent?.includes(msg("artifacts.jobs_tab.output_empty")));
  await waiting.unmount();

  outputRead = "fail";
  const failed = await mount(detail("j1"));
  await flush();
  assert.ok(failed.host.textContent?.includes(msg("artifacts.jobs_tab.output_failed")));
  assert.equal(failed.host.querySelector("pre"), null);
  const retry = () =>
    [...failed.host.querySelectorAll("button")].find((b) => b.textContent === msg("artifacts.retry"));
  outputRead = "fail";
  assert.ok(retry());
  let end: () => void = () => {};
  outputGate = new Promise<void>((resolve) => (end = resolve));
  await act(async () => retry()!.click());
  assert.ok(loading(failed.host), "a retry shows the load, not the old error");
  assert.ok(!retry());
  await act(async () => end());
  await flush();
  outputGate = null;
  outputRead = "ok";
  assert.ok(retry(), "the retry failed too");
  await act(async () => retry()!.click());
  await flush();
  assert.equal(failed.host.querySelector("pre")?.textContent, msg("artifacts.jobs_tab.output_empty"));
  await failed.unmount();
});

void it("a tab that opens during the first read shows its progress and teaches no time", async () => {
  const tab = (loaded: boolean) => (
    <JobsTab only="jobs" jobs={[]} runs={[]} detailId={null} onDetail={() => {}} onChanged={() => {}} loaded={loaded} error={false} />
  );
  let now = performance.now();
  mock.timers.enable({ apis: ["setInterval"] });
  mock.method(performance, "now", () => now);
  const view = await mount(tab(false));
  try {
    now += 6000;
    await act(async () => mock.timers.tick(6000));
    const bar = view.host.querySelector('[role="progressbar"]');
    assert.ok(bar);
    assert.ok(!bar.closest('[role="status"]'), "a live region must not read each tick");
    await view.render(tab(true));
    assert.ok(!view.host.querySelector('[role="progressbar"]'));
    assert.equal(expectedWait("artifacts-tab:jobs"), null);
  } finally {
    mock.restoreAll();
    await view.unmount();
  }
});

/** Count the one-second clocks that run while `body` runs. */
async function withClocks(body: (running: () => number) => Promise<void>) {
  const { setInterval: start, clearInterval: stop } = dom.window;
  const clocks = new Set<unknown>();
  dom.window.setInterval = ((f: () => void, ms?: number) => {
    const id = start(f, ms);
    if (ms === 1_000) clocks.add(id);
    return id;
  }) as never;
  dom.window.clearInterval = ((id: number) => {
    clocks.delete(id);
    stop(id);
  }) as never;
  try {
    await body(() => clocks.size);
  } finally {
    Object.assign(dom.window, { setInterval: start, clearInterval: stop });
  }
}

void it("counts no seconds while the host hides the pane", () =>
  withClocks(async (running) => {
    jobs = [job("j1")];
    const pane = (shown: boolean) => <PaneHost changes={<p>{CHANGES}</p>} conversationId="c1" shown={shown} />;
    const view = await mount(pane(true));
    await openKind("tasks");
    try {
      assert.equal(running(), 1);
      await view.render(pane(false));
      assert.equal(running(), 0);
      await view.render(pane(true));
      assert.equal(running(), 1);
    } finally {
      await view.unmount();
    }
  }));
