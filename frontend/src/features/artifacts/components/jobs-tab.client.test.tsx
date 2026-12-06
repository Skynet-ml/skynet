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
// The library reads stay pending unless a test sets this; a failed read answers 500.
let libraryReads: "pending" | "ok" | "fail" = "pending";
let listsFail = false;
// Only the workspace artifacts read fails; the library and shares reads follow libraryReads.
let artifactsFail = false;
let output = { text: "", offset: 0, next_offset: 0, total: 0 };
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
  if (path.endsWith("/messages"))
    return messageStatus === 200
      ? Response.json(job("j1", { kind: "agent" }))
      : Response.json({ code: "artifacts.jobs.not_messageable" }, { status: messageStatus });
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
  mock.timers.reset();
});

const { createRoot } = await import("react-dom/client");
const { PaneHost } = await import("./PaneHost");
const { JobsTab } = await import("./JobsTab");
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
  return {
    host,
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

void it("always shows the Tasks tab as a fixed tab; with no chat it lists nothing", async () => {
  const empty = await mount(<PaneHost changes={<p>{CHANGES}</p>} conversationId="c1" />);
  assert.ok(tabButton(empty.host));
  await empty.unmount();

  jobs = [job("j1")];
  calls = [];
  const noChat = await mount(<PaneHost changes={<p>{CHANGES}</p>} />);
  assert.ok(tabButton(noChat.host));
  assert.equal(lists(), 0);
  // A pane with no chat reads nothing, so it shows the empty state, not an endless loading line.
  await act(async () => tabButton(noChat.host)!.click());
  assert.equal(noChat.host.querySelector("[data-loading]"), null);
  assert.equal(noChat.host.querySelector("[data-empty] p")?.textContent, msg("artifacts.jobs_tab.empty.none"));
  await noChat.unmount();
});

void it("lists the chat's jobs and runs in one list, each with a kind chip, and the running count", async () => {
  jobs = [job("j1", { created_at: "2026-11-01T09:00:00Z" }), job("j2", { status: "completed" })];
  runs = [run("r1", { status: "success", created_at: "2026-11-01T11:00:00Z" })];
  const view = await mount(<PaneHost changes={<p>{CHANGES}</p>} conversationId="c1" />);
  assert.ok(calls.some((c) => c.url.includes("/artifact-jobs?conversation_id=c1")));
  assert.ok(calls.some((c) => c.url.includes("/artifact-jobs/runs?conversation_id=c1")));
  const tab = tabButton(view.host);
  assert.equal(tab?.textContent, formatMsg("artifacts.jobs_tab.label_running", { count: 1 }));
  await act(async () => tab!.click());
  assert.equal(tab!.getAttribute("aria-current"), "true");
  // Active first: the running job, then the ended items newest first.
  assert.deepEqual(rowIds(view.host), ["job:j1", "run:r1", "job:j2"]);
  const chip = (sel: string) => view.host.querySelector(`${sel} [data-kind-chip]`)?.textContent;
  assert.equal(chip('[data-job="j1"]'), msg("artifacts.jobs_tab.chip.job"));
  assert.equal(chip('[data-run="r1"]'), msg("artifacts.jobs_tab.chip.optimization"));
  // Only an agent job takes a message, so each job row also says Agent or Script.
  assert.equal(view.host.querySelector('[data-job="j1"] [data-job-kind]')?.textContent, msg("artifacts.jobs_tab.chip.script"));
  assert.equal(view.host.querySelector("[data-run=\"r1\"] [data-job-kind]"), null);
  // A run's title opens its detail; a job's title opens the job's details.
  assert.equal(view.host.querySelector('[data-run="r1"] a')?.getAttribute("href"), "/optimizations/r1");
  await act(async () => view.host.querySelector<HTMLButtonElement>('[data-job="j1"] button')!.click());
  await flush();
  assert.equal(view.host.querySelector("h3")?.textContent, "job j1");
  await view.unmount();
});

void it("filters by kind, and a filter with no rows offers to clear it", async () => {
  jobs = [job("j1")];
  runs = [run("r1"), run("r2")];
  const view = await mount(<PaneHost changes={<p>{CHANGES}</p>} conversationId="c1" />);
  await act(async () => tabButton(view.host)!.click());
  const pick = async (value: string) => {
    await act(async () => view.host.querySelector<HTMLButtonElement>(`[data-filter="${value}"]`)!.click());
  };
  await pick("optimizations");
  assert.deepEqual(rowIds(view.host), ["run:r1", "run:r2"]);
  assert.equal(view.host.querySelector('[data-filter="optimizations"]')?.getAttribute("aria-pressed"), "true");
  await pick("jobs");
  assert.deepEqual(rowIds(view.host), ["job:j1"]);
  await pick("all");
  assert.equal(rowIds(view.host).length, 3);

  runs = [];
  await act(async () => window.dispatchEvent(new Event(ARTIFACT_JOBS_CHANGED_EVENT)));
  await flush();
  await pick("optimizations");
  const empty = view.host.querySelector("[data-empty]");
  assert.equal(empty?.querySelector("p")?.textContent, msg("artifacts.jobs_tab.empty.filtered"));
  await act(async () => empty!.querySelector("button")!.click());
  assert.deepEqual(rowIds(view.host), ["job:j1"]);
  assert.equal(view.host.querySelector('[data-filter="all"]')?.getAttribute("aria-pressed"), "true");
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
  runs = [run("r1", { created_at: "2026-11-01T10:00:00Z" })];
  const view = await mount(<PaneHost changes={<p>{CHANGES}</p>} conversationId="c1" />);
  await act(async () => tabButton(view.host)!.click());
  assert.deepEqual(rowIds(view.host), ["run:r1", "job:j-new", "job:j-old"]);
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
  await chooseItem(msg("artifacts.jobs_tab.sort.oldest"));
  assert.deepEqual(rowIds(view.host), ["job:j-old", "run:r1", "job:j-new"]);
  assert.equal(window.localStorage.getItem(TASK_SORT_KEY), "oldest");
  await view.unmount();

  // A new pane in the same browser starts with the saved sort.
  const again = await mount(<PaneHost changes={<p>{CHANGES}</p>} conversationId="c1" />);
  await act(async () => tabButton(again.host)!.click());
  assert.deepEqual(rowIds(again.host), ["job:j-old", "run:r1", "job:j-new"]);
  assert.equal(again.host.querySelector("[data-sort-menu]")?.textContent, msg("artifacts.jobs_tab.sort.oldest"));
  await again.unmount();
});

void it("shows one line and one action for a chat with no tasks and for an empty library", async () => {
  libraryReads = "ok";
  const prompts: string[] = [];
  let shown = 0;
  const view = await mount(
    <PaneHost
      changes={<p>{CHANGES}</p>}
      conversationId="c1"
      onSendError={(p) => prompts.push(p)}
      onShowChat={() => (shown += 1)}
    />,
  );
  await act(async () => tabButton(view.host)!.click());
  const empty = view.host.querySelector("[data-empty]");
  assert.equal(empty?.querySelector("p")?.textContent, msg("artifacts.jobs_tab.empty.none"));
  assert.equal(view.host.querySelector("[data-sort-menu]"), null);
  const ask = empty!.querySelectorAll("button");
  assert.equal(ask.length, 1);
  assert.equal(ask[0]!.textContent, msg("artifacts.jobs_tab.empty.ask"));
  // A double click sends one paid agent turn.
  await act(async () => {
    ask[0]!.click();
    ask[0]!.click();
  });
  await act(async () => ask[0]!.click());
  assert.deepEqual(prompts, [msg("artifacts.jobs_tab.empty.ask_prompt")]);
  assert.equal(shown, 1);
  assert.equal(ask[0]!.disabled, true);

  const library = [...view.host.querySelectorAll<HTMLButtonElement>('[role="group"] button')].find((b) =>
    b.textContent?.startsWith(msg("artifacts.library.tab")),
  );
  await act(async () => library!.click());
  const libraryEmpty = view.host.querySelector("[data-empty]");
  assert.equal(libraryEmpty?.querySelector("p")?.textContent, msg("artifacts.library.empty_all.text"));
  const build = libraryEmpty!.querySelectorAll("button");
  assert.equal(build.length, 1);
  await act(async () => {
    build[0]!.click();
    build[0]!.click();
  });
  await act(async () => build[0]!.click());
  assert.deepEqual(prompts, [msg("artifacts.jobs_tab.empty.ask_prompt"), msg("artifacts.library.empty_all.ask_prompt")]);
  assert.equal(build[0]!.disabled, true);
  await view.unmount();
});

void it("gives a new chat a fresh ask button and resets the filter to All", async () => {
  libraryReads = "ok";
  const prompts: string[] = [];
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  const show = async (chat: string) => {
    await act(async () =>
      root.render(
        <PaneHost
          changes={<p>{CHANGES}</p>}
          chatKey={`local:${chat}`}
          conversationId={chat}
          onSendError={(p) => prompts.push(p)}
        />,
      ),
    );
    await flush();
    await flush();
  };
  const askButton = () => host.querySelector<HTMLButtonElement>("[data-empty] button");
  await show("c1");
  await act(async () => tabButton(host)!.click());
  await act(async () => askButton()!.click());
  assert.equal(askButton()?.disabled, true);
  await show("c2");
  // A chat change resets the pane's tabs (SKY-1150), so the Tasks tab opens again.
  await act(async () => tabButton(host)!.click());
  assert.equal(askButton()?.disabled, false, "the new chat's ask button is enabled");

  const library = () =>
    [...host.querySelectorAll<HTMLButtonElement>('[role="group"] button')].find((b) =>
      b.textContent?.startsWith(msg("artifacts.library.tab")),
    )!;
  await act(async () => library().click());
  await act(async () => askButton()!.click());
  assert.equal(askButton()?.disabled, true);
  await show("c3");
  await act(async () => library().click());
  assert.equal(askButton()?.disabled, false, "the library ask button is enabled for the new chat");
  assert.equal(prompts.length, 2);

  jobs = [job("j1")];
  runs = [run("r1")];
  await show("c4");
  await act(async () => tabButton(host)!.click());
  await flush();
  await act(async () => host.querySelector<HTMLButtonElement>('[data-filter="jobs"]')!.click());
  assert.deepEqual(rowIds(host), ["job:j1"]);
  await show("c5");
  await act(async () => tabButton(host)!.click());
  await flush();
  assert.equal(host.querySelector('[data-filter="all"]')?.getAttribute("aria-pressed"), "true");
  assert.deepEqual(rowIds(host).sort(), ["job:j1", "run:r1"]);
  await act(async () => root.unmount());
  host.remove();
});

void it("shows no ask action until the lists load, and a Retry when a read fails", async () => {
  listsFail = true;
  const prompts: string[] = [];
  const view = await mount(
    <PaneHost changes={<p>{CHANGES}</p>} conversationId="c1" onSendError={(p) => prompts.push(p)} />,
  );
  const buttons = (el: Element | null) => [...(el?.querySelectorAll("button") ?? [])].map((b) => b.textContent);
  await act(async () => tabButton(view.host)!.click());
  assert.equal(view.host.querySelector("[data-empty]"), null, "a failed read is not an empty chat");
  const failed = view.host.querySelector("[data-load-error]");
  assert.equal(failed?.querySelector("p")?.textContent, msg("artifacts.jobs_tab.load_failed"));
  assert.deepEqual(buttons(failed), [msg("artifacts.retry")]);
  listsFail = false;
  await act(async () => failed!.querySelector("button")!.click());
  await flush();
  assert.equal(view.host.querySelector("[data-empty] p")?.textContent, msg("artifacts.jobs_tab.empty.none"));

  const library = [...view.host.querySelectorAll<HTMLButtonElement>('[role="group"] button')].find((b) =>
    b.textContent?.startsWith(msg("artifacts.library.tab")),
  );
  await act(async () => library!.click());
  assert.equal(view.host.querySelector("[data-empty]"), null, "pending library reads are not an empty library");
  assert.equal(view.host.querySelector("[data-loading]")?.textContent, msg("artifacts.loading"));
  libraryReads = "fail";
  await act(async () => window.dispatchEvent(new Event("focus")));
  await flush();
  const libraryFailed = view.host.querySelector("[data-load-error]");
  assert.equal(libraryFailed?.querySelector("p")?.textContent, msg("artifacts.library.load_failed"));
  assert.deepEqual(buttons(libraryFailed), [msg("artifacts.retry")]);
  libraryReads = "ok";
  await act(async () => libraryFailed!.querySelector("button")!.click());
  await flush();
  assert.equal(view.host.querySelector("[data-empty] p")?.textContent, msg("artifacts.library.empty_all.text"));
  assert.deepEqual(prompts, [], "no read state sends a prompt");
  await view.unmount();
});

void it("keeps a used ask button disabled when a blank chat becomes a chat and across tab switches", async () => {
  libraryReads = "ok";
  const prompts: string[] = [];
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  const show = async (chat: string | null) => {
    await act(async () =>
      root.render(
        <PaneHost
          changes={<p>{CHANGES}</p>}
          chatKey={chat && `local:${chat}`}
          adoptedChatKey={chat && `local:${chat}`}
          conversationId={chat}
          onSendError={(p) => prompts.push(p)}
        />,
      ),
    );
    await flush();
    await flush();
  };
  const askButton = () => host.querySelector<HTMLButtonElement>("[data-empty] button");
  const library = () =>
    [...host.querySelectorAll<HTMLButtonElement>('[role="group"] button')].find((b) =>
      b.textContent?.startsWith(msg("artifacts.library.tab")),
    )!;
  await show(null);
  await act(async () => tabButton(host)!.click());
  await act(async () => askButton()!.click());
  // The ask creates the chat: the blank chat becomes c1, and it is the same chat.
  await show("c1");
  assert.equal(tabButton(host)?.getAttribute("aria-current"), "true");
  assert.equal(askButton()?.disabled, true, "the adopted chat keeps the used ask button");
  await act(async () => askButton()!.click());
  await act(async () => library().click());
  assert.equal(askButton()?.disabled, false, "the library ask is a separate action");
  await act(async () => tabButton(host)!.click());
  assert.equal(askButton()?.disabled, true, "a tab switch does not enable the used ask button");
  await act(async () => askButton()!.click());
  assert.deepEqual(prompts, [msg("artifacts.jobs_tab.empty.ask_prompt")]);
  await act(async () => root.unmount());
  host.remove();
});

void it("shows a plain line with no ask action for a hosted chat", async () => {
  libraryReads = "ok";
  const prompts: string[] = [];
  const view = await mount(
    <PaneHost changes={<p>{CHANGES}</p>} chatKey="hosted:h1" conversationId={null} onSendError={(p) => prompts.push(p)} />,
  );
  await act(async () => tabButton(view.host)!.click());
  // The pane cannot read a hosted chat's tasks, so the tab must not say the chat has none.
  assert.equal(view.host.querySelector("[data-hosted]")?.textContent, msg("artifacts.jobs_tab.hosted"));
  assert.equal(view.host.querySelector("[data-empty]"), null);
  const ask = [...view.host.querySelectorAll("button")].filter((b) => b.textContent === msg("artifacts.jobs_tab.empty.ask"));
  assert.equal(ask.length, 0);
  assert.deepEqual(prompts, []);
  await view.unmount();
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

void it("shows a loading line, not the ask action, while the first read of a chat is pending", async () => {
  const view = await mount(
    <JobsTab jobs={[]} runs={[]} detailId={null} onDetail={() => {}} onChanged={() => {}} onAskAgent={() => {}} loaded={false} error={false} />,
  );
  assert.equal(view.host.querySelector("[data-empty]"), null);
  assert.equal(view.host.querySelector("[data-loading]")?.textContent, msg("artifacts.loading"));
  assert.equal(view.host.querySelectorAll("button").length, 0);
  await view.unmount();
});

void it("keeps job actions and run actions in separate menus", async () => {
  jobs = [job("j1", { kind: "agent" }), job("j2")];
  runs = [run("r1")];
  const view = await mount(<PaneHost changes={<p>{CHANGES}</p>} conversationId="c1" />);
  await act(async () => tabButton(view.host)!.click());
  const trigger = (sel: string) =>
    view.host.querySelector<HTMLElement>(`${sel} [aria-haspopup="menu"]`) ?? assert.fail(`menu of ${sel}`);

  const agentItems = await openMenu(trigger('[data-job="j1"]'));
  assert.deepEqual(agentItems, [msg("artifacts.jobs_tab.details"), msg("artifacts.job.stop"), msg("artifacts.jobs_tab.message")]);
  await closeMenu();
  // A script job takes no message.
  const scriptItems = await openMenu(trigger('[data-job="j2"]'));
  assert.deepEqual(scriptItems, [msg("artifacts.jobs_tab.details"), msg("artifacts.job.stop")]);
  await closeMenu();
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
  await act(async () => tabButton(view.host)!.click());
  await openMenu(view.host.querySelector<HTMLElement>('[data-job="j1"] [aria-haspopup="menu"]')!);
  const before = lists();
  await chooseItem(msg("artifacts.job.stop"));
  await flush();
  assert.ok(calls.some((c) => c.method === "POST" && c.url.endsWith("/artifact-jobs/j1/stop")));
  assert.ok(lists() > before);
  await view.unmount();
});

void it("sends a message to a running agent job and shows the 409 refusal", async () => {
  const agent = job("j1", { kind: "agent" }) as never;
  const view = await mount(<JobsTab jobs={[agent]} runs={[]} detailId={null} onDetail={() => {}} onChanged={() => {}} loaded error={false} />);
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
  await act(async () => tabButton(view.host)!.click());
  assert.equal(view.host.querySelector("[data-ended-dot]"), null);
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
  await act(async () => tabButton(view.host)!.click());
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
  await act(async () => tabButton(view.host)!.click());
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
    (b) => b.textContent === msg("artifacts.jobs_tab.details"),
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
    ![...alone.host.querySelectorAll("button")].some((b) => b.textContent === msg("artifacts.jobs_tab.details")),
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
    [...view.host.querySelectorAll("button")].some((b) => b.textContent === msg("artifacts.jobs_tab.details"));
  assert.equal(hasDetails(), false, "a pane in a hidden step does not count");
  await act(async () => view.host.querySelector("[data-step]")!.removeAttribute("hidden"));
  await flush();
  assert.equal(hasDetails(), true, "the pane on screen counts");
  await act(async () => view.host.querySelector("[data-step]")!.setAttribute("hidden", ""));
  await flush();
  assert.equal(hasDetails(), false);
  await view.unmount();
});
