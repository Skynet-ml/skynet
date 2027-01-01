/*
 * The Background tasks tab (SKY-1341) in jsdom. node --test cannot load .tsx, so a
 * jiti child runs it. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, it } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { act } from "react";

import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { AgentMessage, AgentToolCall } from "@/shared/ui/agent/types";

import type { ChatRun } from "../lib/api";
import type { BackgroundShell } from "../lib/background-tasks";

// A shared module reaches a stylesheet, which Node cannot load.
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.endsWith(".css")) return { shortCircuit: true, url: "data:text/javascript," };
    return nextResolve(specifier, context);
  },
});

const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "https://example.test/" });
dom.window.setInterval = ((f: () => void, ms?: number) =>
  globalThis.setInterval(f, ms)) as unknown as typeof dom.window.setInterval;
dom.window.clearInterval = ((id: number) =>
  globalThis.clearInterval(id)) as unknown as typeof dom.window.clearInterval;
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
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ = buildActiveCatalog("en");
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
  IntersectionObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
  IS_REACT_ACT_ENVIRONMENT: true,
  requestAnimationFrame: (f: () => void) => setTimeout(f, 0),
  cancelAnimationFrame: (id: number) => clearTimeout(id),
  matchMedia,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });

const { createRoot } = await import("react-dom/client");
// The agent bubble loads Markdown with next/dynamic. Under jiti a render can
// reach that module before it finishes loading, so load it first.
await import("@/shared/ui/agent/message-markdown");
const tab = await import("./subagents-tab");
const registry = await import("./registry");
const { dispatchGeneralistEvent } = await import("../../agent-panel/lib/stream-events");
const { addTranscriptChunk, listSubagents } = await import("../../agent-panel/lib/subagent-calls");
const { formatMsg, msg } = await import("@/shared/lib/messages");
const { modelDisplayName } = await import("@/shared/lib/model-provider");
const { effortLabel } = await import("@/shared/lib/model-efforts");
const { SubagentModelChip, subagentModel } = await import("@/shared/ui/agent/subagent-model");

// A model chip's name and effort; its provider logo can load later and adds its own text.
function chip(el: Element | null | undefined): [string | null, string | null] {
  assert.ok(el, "the row shows a model chip");
  // The logo and the name are both ltr spans; the name is the last of them.
  const name = [...el.querySelectorAll(':scope > span[dir="ltr"]')].at(-1) ?? null;
  const effort = el.lastElementChild === name ? null : el.lastElementChild;
  return [name?.textContent ?? null, effort?.textContent ?? null];
}
const named = (id: string, effort: string) => [modelDisplayName(id), effortLabel(effort)];

after(() => dom.window.close());
const roots: Array<() => Promise<void>> = [];
afterEach(async () => {
  while (roots.length) await roots.pop()!();
  tab.publishSubagents(null);
});

const T0 = 1_700_000_000_000;

function call(id: string, over: Partial<AgentToolCall> = {}, payload: Record<string, unknown> = {}): AgentToolCall {
  return {
    id,
    tool: "subagent",
    reason: "",
    status: "done",
    startedAt: T0,
    endedAt: T0 + 5_000,
    ...over,
    payload: { arguments: {}, ...payload },
  } as AgentToolCall;
}

function child(id: string, parentId: string, over: Partial<AgentToolCall> = {}): AgentToolCall {
  return call(id, { tool: "read", reason: `read ${id}`, ...over }, { parentId });
}

// A saved turn: one finished subagent, one stopped, one running with two calls.
function savedTurn(): AgentMessage[] {
  const done = call(
    "sa-done",
    { endedAt: T0 + 65_000 },
    {
      kind: "subagent",
      arguments: { task: "Find the flaky test\nLook in tests/ only.", model: "gpt-5", effort: "high" },
      result: "The flaky test is test_retry.\nIt sleeps on a real clock.",
      transcript: [
        { kind: "thinking", text: "Plan the search", at: T0 + 100, end: T0 + 900, tools: 0 },
        { kind: "text", text: "I read the tests first.", at: T0 + 1_000, end: T0 + 1_500, tools: 0 },
        { kind: "text", text: "Done reading.", at: T0 + 3_000, end: T0 + 3_100, tools: 1 },
      ],
    },
  );
  const stopped = call(
    "sa-stopped",
    {},
    { kind: "subagent", arguments: { task: "Stop me" }, stopped: true, result: "The user stopped this subagent." },
  );
  const running = call(
    "sa-run",
    { status: "running", endedAt: undefined },
    { kind: "subagent", arguments: { description: "Check the docs", prompt: "Read docs/", model: "sonnet" } },
  );
  return [
    { role: "user", content: "go" },
    {
      role: "assistant",
      content: "",
      toolCalls: [
        done,
        child("c1", "sa-done"),
        stopped,
        running,
        child("c2", "sa-run"),
        child("c3", "sa-run", { status: "running", reason: "grep docs" }),
      ],
    },
  ];
}

interface Source {
  stops: string[];
  stopAlls: number;
}

function publish(
  messages: AgentMessage[],
  defaults?: { modelId: string | null; effort: string | null },
  shells: BackgroundShell[] = [],
  renderShell?: (shell: BackgroundShell) => React.ReactNode,
  waiting?: string,
): Source {
  const seen: Source = { stops: [], stopAlls: 0 };
  tab.publishSubagents({
    items: listSubagents(messages),
    shells,
    renderShell,
    defaults: defaults && (() => defaults),
    renderToolCall: (c) => <div data-call={c.id}>{c.reason}</div>,
    isStepCall: () => false,
    formatElapsed: (ms) => `${ms} ms`,
    canStop: () => true,
    isWaiting: (c) => c.id === waiting,
    stop: (id) => seen.stops.push(id),
    stopAll: () => {
      seen.stopAlls += 1;
    },
  });
  return seen;
}

async function mount(node: React.ReactNode) {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  await act(async () => root.render(node));
  roots.push(async () => {
    await act(async () => root.unmount());
    host.remove();
  });
  return host;
}

// The tab's body, with the pane's ref state kept here as PaneHost keeps it.
function Pane({ initial, runs = [], shown }: { initial: string | null; runs?: ChatRun[]; shown?: boolean }) {
  const [state, setState] = React.useState(() =>
    registry.openTab(registry.EMPTY_TABS, { kind: "subagents", ref: initial, preview: false }),
  );
  const opened = state.tabs[0]!;
  const ctx = {
    chatKey: "chat-1",
    shown,
    background: { runs, refresh() {} },
    setTabRef: (id: string, ref: string | null) => setState((s) => registry.setTabRef(s, id, ref)),
  };
  const Body = tab.subagentsTab.Body;
  return (
    <div data-ref={opened.ref ?? ""}>
      <Body ctx={ctx as never} tab={opened} active />
    </div>
  );
}

const click = (el: Element | null | undefined) =>
  act(async () => {
    assert.ok(el, "the element is on screen");
    (el as HTMLElement).click();
  });

void it("keeps a background subagent running after its launch, and never shows the launch text as its report", async () => {
  const launched = (id: string, end: Record<string, unknown> = {}) =>
    call(
      id,
      { tool: "Agent" },
      {
        kind: "subagent",
        background: true,
        arguments: { description: `Task ${id}`, run_in_background: true },
        result: "Async agent launched successfully. agentId: x1",
        ...end,
      },
    );
  const messages: AgentMessage[] = [
    {
      role: "assistant",
      content: "",
      toolCalls: [
        launched("open"),
        launched("ok", { backgroundEnd: "completed", backgroundEndedAt: T0 + 60_000 }),
        launched("cut", { backgroundEnd: "cancelled", backgroundEndedAt: T0 + 60_000 }),
      ],
    },
  ];
  const info = Object.fromEntries(
    listSubagents(messages).map((entry) => [entry.call.id, tab.subagentInfo(entry, T0 + 90_000)]),
  );
  assert.deepEqual([info.open!.status, info.open!.elapsedMs], ["running", 90_000]);
  assert.deepEqual([info.ok!.status, info.ok!.elapsedMs], ["done", 60_000]);
  assert.equal(info.cut!.status, "stopped");
  publish(messages);
  const host = await mount(<Pane initial="ok" />);
  assert.ok(!host.textContent!.includes("launched successfully"));
});

void it("shows that a running helper waits for the user, in its row and in its chat", async () => {
  const helper = (id: string, over: Partial<AgentToolCall> = {}) =>
    call(id, over, { kind: "subagent", arguments: { task: "Read every file\nin src", description: `Review ${id}` } });
  const live = { status: "running", endedAt: null } as Partial<AgentToolCall>;
  publish(
    [{ role: "assistant", content: "", toolCalls: [helper("asks", live), helper("works", live)] }],
    undefined,
    [],
    undefined,
    "asks",
  );
  const host = await mount(<Pane initial={null} />);
  const row = (id: string) => host.querySelector(`[data-subagent="${id}"]`)!;
  assert.equal(row("asks").querySelector("[data-name]")!.textContent, "Review asks");
  assert.equal(row("asks").querySelector("[data-state-label]")!.textContent, msg("sidebar.chats.status_waiting"));
  assert.ok(row("asks").querySelector("[data-waiting]"));
  assert.equal(row("works").querySelector("[data-state-label]")!.textContent, msg("agent.subagents.status.running"));
  assert.equal(row("works").querySelector("[data-waiting]"), null);
  await click(row("asks").querySelector("button"));
  assert.ok(host.querySelector("[data-status-label]")!.textContent!.includes(msg("sidebar.chats.status_waiting")));
});

void it("lists one row for a helper with follow-ups, and its chat holds every task in order", async () => {
  const ask = (id: string, task: string, helper?: string, over: Partial<AgentToolCall> = {}) =>
    call(id, over, { kind: "subagent", arguments: { task, ...(helper ? { helper } : {}) }, result: `Did ${task}` });
  const rows = (host: Element) => [...host.querySelectorAll("[data-subagent]")].map((el) => el.getAttribute("data-subagent"));
  const turn = (...toolCalls: AgentToolCall[]): AgentMessage[] => [{ role: "assistant", content: "", toolCalls }];
  publish(turn(ask("h1", "first"), ask("other", "alone"), ask("h2", "second", "h1"), ask("h3", "third", "h1")));
  const host = await mount(<Pane initial={null} />);
  assert.deepEqual(rows(host).sort(), ["h3", "other"]);
  await click(host.querySelector('[data-subagent="h3"] button'));
  const text = host.querySelector("[data-subagent-chat]")!.textContent!;
  const places = ["Did first", "Did second", "Did third"].map((t) => text.indexOf(t));
  assert.ok(places.every((p) => p >= 0) && places[0]! < places[1]! && places[1]! < places[2]!, text);
  assert.ok(!text.includes("Did alone"));
  await act(async () => {
    publish(turn(ask("h1", "first", undefined, { status: "running", endedAt: null }), ask("h2", "second", "h1")));
  });
  assert.deepEqual(rows(host).sort(), ["h1", "h2"], "a task that still runs keeps its row and its Stop");
});

void it("reads a row's name, model and effort, status, time, calls, activity and report", () => {
  const items = listSubagents(savedTurn());
  assert.deepEqual(
    items.map((i) => i.call.id),
    ["sa-run", "sa-stopped", "sa-done"],
    "newest first",
  );
  const [run, stopped, done] = items.map((i) => tab.subagentInfo(i, T0 + 12_000));
  assert.equal(done!.name, "Find the flaky test");
  assert.equal(done!.modelId, "gpt-5");
  assert.equal(done!.effort, "high");
  assert.equal(done!.status, "done");
  assert.equal(done!.elapsedMs, 65_000, "a finished subagent shows its total time");
  assert.equal(done!.report, "The flaky test is test_retry.");
  assert.equal(done!.activity, null);
  assert.equal(stopped!.status, "stopped");
  assert.equal(stopped!.report, null, "the status label, not the English stop report, says it stopped");
  assert.deepEqual(
    tab.subagentMessages(items[1]!).map((m) => m.content),
    ["Stop me", ""],
  );
  assert.equal(run!.name, "Check the docs");
  assert.equal(run!.task, "Read docs/");
  assert.equal(run!.modelId, "sonnet");
  assert.equal(run!.effort, null);
  assert.equal(run!.status, "running");
  assert.equal(run!.elapsedMs, 12_000, "a running subagent shows its live time");
  assert.equal(run!.activity, "grep docs");
  assert.equal(run!.report, null);
  const waits = { kind: "subagent", waiting: true };
  const queued = call("q", { status: "running", endedAt: null }, waits);
  assert.equal(tab.subagentInfo({ call: queued, children: [] }, T0).activity, msg("agent.subagent.waiting_memory"));
  assert.equal(tab.subagentInfo({ call: call("e", { status: "error" }, waits), children: [] }, T0).activity, null);
  const failed = tab.subagentInfo({ call: call("f", { status: "error" }, { kind: "subagent" }), children: [] }, T0);
  assert.equal(failed.status, "failed");
  assert.equal(failed.name, msg("agent.subagents.unnamed"));
  const closed = { kind: "subagent", backgroundEnd: "lost", backgroundReason: "app_closed", result: "The English report." };
  const lost = tab.subagentInfo({ call: call("l", { status: "error" }, closed), children: [] }, T0);
  assert.deepEqual([lost.status, lost.elapsedMs], ["lost", null], "nobody knows when it ended");
  assert.equal(lost.report, null, "the status label says why, live and after a reload");
});

void it("lists Active and Done subagents and stops one or all", async () => {
  const seen = publish(savedTurn());
  const host = await mount(<Pane initial={null} />);
  const active = host.querySelector('[data-section="active"]')!;
  const done = host.querySelector('[data-section="done"]')!;
  assert.deepEqual(
    [...active.querySelectorAll("[data-subagent]")].map((r) => r.getAttribute("data-subagent")),
    ["sa-run"],
  );
  assert.deepEqual(
    [...done.querySelectorAll("[data-subagent]")].map((r) => r.getAttribute("data-subagent")),
    ["sa-stopped", "sa-done"],
  );
  assert.equal(
    active.querySelector("h3")!.textContent!.startsWith(formatMsg("agent.background.running_count", { count: 1 })),
    true,
  );
  assert.equal(done.querySelector("h3"), null, "ended subagents follow the active ones with no heading");
  const row = active.querySelector('[data-subagent="sa-run"]')!;
  assert.equal(row.querySelector("[data-name]")!.textContent, "Check the docs");
  assert.deepEqual(chip(row.querySelector("[data-model]")), ["Sonnet", null], "a bare CLI alias reads as its family name");
  assert.ok(!(row.textContent ?? "").includes("1/2"), "a row shows no call count");
  assert.equal(row.querySelector("[data-detail]")!.textContent, "grep docs");
  assert.ok(row.querySelector("[data-elapsed]"));
  const doneRow = done.querySelector('[data-subagent="sa-done"]')!;
  assert.deepEqual(chip(doneRow.querySelector("[data-model]")), named("gpt-5", "high"));
  assert.equal(doneRow.querySelector("[data-detail]")!.textContent, "The flaky test is test_retry.");
  assert.equal(doneRow.querySelector("[data-elapsed]")!.textContent, "65000 ms", "the chat's own format");
  assert.equal(done.querySelector('[data-subagent="sa-stopped"] [data-status="stopped"]') !== null, true);
  assert.equal(
    done.querySelector('[data-subagent="sa-stopped"] [data-model]'),
    null,
    "a call that names no model, in a chat with no model, shows no chip",
  );
  assert.equal(done.querySelectorAll("button").length, 2, "an ended subagent has no Stop");

  const stop = row.querySelector(
    `button[aria-label="${formatMsg("agent.background.stop_named", { title: "Check the docs" })}"]`,
  );
  await click(stop);
  assert.deepEqual(seen.stops, ["sa-run"]);
  await click(active.querySelector("[data-stop-all]"));
  assert.equal(seen.stopAlls, 1);
});

void it("shows the chat's model and effort for a subagent call that names none", async () => {
  publish(savedTurn(), { modelId: "gpt-5", effort: "low" });
  const host = await mount(<Pane initial={null} />);
  const stopped = host.querySelector('[data-subagent="sa-stopped"] [data-model]');
  assert.deepEqual(chip(stopped), named("gpt-5", "low"), "the call names none, so the chat's shows");
  const own = host.querySelector('[data-subagent="sa-done"] [data-model]');
  assert.deepEqual(chip(own), named("gpt-5", "high"), "the call's own effort wins");
});

void it("marks each subagent's status in the colors of optimization and chat rows", async () => {
  const turn = savedTurn();
  turn[1]!.toolCalls!.push(call("sa-failed", { status: "error" }, { kind: "subagent", arguments: { task: "Fail" } }));
  publish(turn);
  const host = await mount(<Pane initial={null} />);
  const mark = (id: string) => host.querySelector(`[data-subagent="${id}"] [data-status] [role="img"]`)!;
  assert.equal(mark("sa-run").getAttribute("aria-label"), msg("agent.subagents.status.running"));
  assert.ok(mark("sa-run").querySelector("svg"), "a running subagent shows the working arc");
  const dot = (id: string) => (mark(id).firstElementChild as HTMLElement).style.backgroundColor;
  assert.equal(dot("sa-done"), "var(--status-success)");
  assert.equal(dot("sa-failed"), "var(--status-failed)");
  assert.equal(dot("sa-stopped"), "var(--status-cancelled)");
  assert.equal(mark("sa-failed").getAttribute("aria-label"), msg("agent.subagents.status.failed"));
});

void it("reads a subagent call's model and effort, and shows no chip when it names neither", async () => {
  assert.deepEqual(subagentModel({ model: " gpt-5 ", reasoning_effort: "high" }), { modelId: "gpt-5", effort: "high" });
  assert.deepEqual(subagentModel({ model: "", effort: "  ", reasoning_effort: 3 }), { modelId: null, effort: null });
  const none = { modelId: null, effort: null };
  const host = await mount(
    <>
      <div data-case="none">
        <SubagentModelChip model={none} />
      </div>
      <div data-case="effort">
        <SubagentModelChip model={{ modelId: null, effort: "high" }} />
      </div>
      <div data-case="fallback">
        <SubagentModelChip model={{ modelId: "sonnet", effort: null }} fallback={{ modelId: "gpt-5", effort: "low" }} />
      </div>
      <div data-case="chat-model">
        <SubagentModelChip model={none} fallback={{ modelId: "claude-code/sonnet", effort: null, name: "Sonnet 4.5" }} />
      </div>
    </>,
  );
  const at = (name: string) => host.querySelector(`[data-case="${name}"]`)!;
  assert.equal(at("none").innerHTML, "");
  assert.deepEqual(chip(at("effort").querySelector("[data-model]")), [null, effortLabel("high")]);
  assert.deepEqual(
    chip(at("fallback").querySelector("[data-model]")),
    ["Sonnet", effortLabel("low")],
    "the call's own model wins, and the chat's effort fills the gap",
  );
  assert.deepEqual(
    chip(at("chat-model").querySelector("[data-model]")),
    ["Sonnet 4.5", null],
    "the chat's model reads as the composer names it",
  );
});

void it("opens a subagent's own chat in order, and goes back to the list", async () => {
  publish(savedTurn());
  const host = await mount(<Pane initial={null} />);
  await click(host.querySelector('[data-subagent="sa-done"] button'));
  assert.equal(host.querySelector("[data-ref]")!.getAttribute("data-ref"), "sa-done");
  const chat = host.querySelector("[data-subagent-chat]")!;
  // A finished turn folds its earlier work, as in the main chat; open it.
  assert.ok(!(chat.textContent ?? "").includes("I read the tests first."), "the earlier work starts folded");
  await click(chat.querySelector('button[aria-expanded="false"]'));
  const text = chat.textContent ?? "";
  const at = (needle: string) => {
    const i = text.indexOf(needle);
    assert.ok(i >= 0, `the chat shows ${needle}`);
    return i;
  };
  // The task, its first text, its call, the next text, then the report.
  const order = [
    at("Find the flaky test"),
    at("I read the tests first."),
    at("read c1"),
    at("Done reading."),
    at("It sleeps on a real clock."),
  ];
  assert.deepEqual(
    order,
    [...order].sort((a, b) => a - b),
  );
  assert.equal(chat.querySelector("textarea"), null, "the user cannot type to a subagent");
  const header = host.querySelector("header")!;
  assert.equal(header.querySelector("[data-name]")!.textContent, "Find the flaky test");
  assert.deepEqual(chip(header.querySelector("[data-model]")), named("gpt-5", "high"));
  assert.equal(header.querySelector("[data-status-label]")!.getAttribute("data-status-label"), "done");
  await click(host.querySelector("[data-back]"));
  assert.equal(host.querySelector("[data-ref]")!.getAttribute("data-ref"), "");
  assert.ok(host.querySelector('[data-section="active"]'));
});

void it("says in a lost subagent's own chat why it was lost", async () => {
  const messages = savedTurn();
  const lost = messages.flatMap((m) => m.toolCalls ?? []).find((c) => c.id === "sa-done")!;
  lost.payload = { ...lost.payload, background: true, backgroundEnd: "lost", backgroundReason: "cli_closed" };
  publish(messages);
  const host = await mount(<Pane initial="sa-done" />);
  const status = host.querySelector("header [data-status-label]")!;
  assert.equal(status.getAttribute("data-status-label"), "lost");
  assert.equal(status.querySelector("[data-reason]")!.textContent, msg("agent.background.reason.cli_closed"));
});

void it("shows a subagent's own to-do list calls in its chat", async () => {
  const messages = savedTurn();
  messages[1]!.toolCalls!.push(child("todo", "sa-done", { tool: "TodoWrite", reason: "2 to-dos" }));
  publish(messages);
  const host = await mount(<Pane initial="sa-done" />);
  assert.ok(host.querySelector('[data-call="todo"]'));
});

void it("builds a subagent's messages: task first, thinking before its calls, report last", () => {
  const items = listSubagents(savedTurn());
  const messages = tab.subagentMessages(items.find((i) => i.call.id === "sa-done")!);
  assert.equal(messages[0]!.role, "user");
  assert.equal(messages[0]!.content, "Find the flaky test\nLook in tests/ only.");
  const shown = messages.filter((m) => !m.hidden);
  assert.deepEqual(
    shown.slice(1).map((m) => [m.content, (m.toolCalls ?? []).map((c) => c.id)]),
    [
      ["I read the tests first.", []],
      ["Done reading.", ["c1"]],
      ["The flaky test is test_retry.\nIt sleeps on a real clock.", []],
    ],
  );
  assert.equal(shown[1]!.thinkingSegments![0]!.reasoning, "Plan the search");
  assert.equal(shown[1]!.thinkingSegments![0]!.toolsBefore, 0);
});

void it("keeps subagent text and thinking out of the main chat and in the subagent's transcript", () => {
  const seen: string[] = [];
  const patches: Array<{ kind: string; chunk: string }> = [];
  const handlers = {
    onReasoningPatch: (chunk: string) => seen.push(`reasoning:${chunk}`),
    onMessagePatch: (chunk: string, meta?: { parentId?: string }) =>
      seen.push(meta?.parentId ? `child:${chunk}` : `main:${chunk}`),
    onToolEnd: (ev: { id: string }) => seen.push(`end:${ev.id}`),
    onSubagentPatch: (p: { parentId: string; kind: string; chunk: string }) =>
      patches.push({ kind: p.kind, chunk: `${p.parentId}:${p.chunk}` }),
  };
  const unknown = () => "unknown";
  dispatchGeneralistEvent(handlers as never, "reasoning_patch", { chunk: "sub thought", parent_id: "sa" }, unknown);
  dispatchGeneralistEvent(handlers as never, "reasoning_patch", { chunk: "main thought" }, unknown);
  dispatchGeneralistEvent(handlers as never, "message_patch", { chunk: "sub text", parent_id: "sa" }, unknown);
  dispatchGeneralistEvent(handlers as never, "message_patch", { chunk: "main text" }, unknown);
  dispatchGeneralistEvent(handlers as never, "tool_end", { id: "c1", status: "ok", parent_id: "sa" }, unknown);
  assert.deepEqual(seen, ["reasoning:main thought", "child:sub text", "main:main text", "end:c1"]);
  assert.deepEqual(patches, [
    { kind: "thinking", chunk: "sa:sub thought" },
    { kind: "text", chunk: "sa:sub text" },
  ]);

  let entries = addTranscriptChunk([], "text", "Hel", 0, 0, T0);
  entries = addTranscriptChunk(entries, "text", "lo", 0, 0, T0 + 1);
  entries = addTranscriptChunk(entries, "thinking", "hm", 0, 1, T0 + 2);
  assert.deepEqual(
    entries.map((e) => [e.kind, e.text, e.tools]),
    [
      ["text", "Hello", 0],
      ["thinking", "hm", 1],
    ],
  );
});

void it("restores the open tab and its selected subagent after a reload", async () => {
  let state = registry.openTab(registry.EMPTY_TABS, { kind: "subagents", ref: null, preview: false });
  // An Open on an inline subagent row selects that subagent in the one Subagents tab.
  state = registry.openTab(state, { kind: "subagents", ref: "sa-done", preview: false });
  assert.equal(state.tabs.length, 1);
  assert.equal(state.tabs[0]!.ref, "sa-done");
  const saved = JSON.parse(JSON.stringify(registry.paneTabsSnapshot(state)));
  const restored = registry.parsePaneTabs(saved);
  assert.equal(restored.active, "subagents");
  assert.equal(restored.tabs[0]!.ref, "sa-done");

  // The saved messages keep each subagent's transcript, so the reloaded chat is the same.
  publish(JSON.parse(JSON.stringify(savedTurn())));
  const host = await mount(<Pane initial={restored.tabs[0]!.ref} />);
  const chat = host.querySelector("[data-subagent-chat]")!;
  await click(chat.querySelector('button[aria-expanded="false"]'));
  const text = chat.textContent ?? "";
  assert.ok(text.includes("I read the tests first."));
  assert.ok(text.includes("It sleeps on a real clock."));
});

const SHELL: BackgroundShell = {
  id: "sh",
  name: "",
  command: "",
  state: "running",
  startedAt: T0,
  canStop: true,
  endedAt: null,
  reason: null,
  exitCode: null,
  output: null,
};

void it("stops a shell command, says why one was lost, and opens its command and output", async () => {
  const seen = publish(
    [],
    undefined,
    [
      { ...SHELL, id: "run", name: "dev", command: "npm run dev", output: "ready" },
      { ...SHELL, id: "gone", name: "old", state: "lost", reason: "app_closed" },
    ],
    (s) => <pre>{`${s.command}|${s.output}`}</pre>,
  );
  const host = await mount(<Pane initial={null} />);
  const row = (id: string) => host.querySelector(`[data-task="${id}"]`)!;
  assert.equal(row("gone").querySelector("[data-state-label]")!.textContent, msg("agent.subagents.status.lost"));
  assert.equal(row("gone").querySelector("[data-reason]")!.textContent, msg("agent.background.reason.app_closed"));
  assert.equal(row("run").querySelector("[data-command]"), null, "closed at first");
  await click(row("run").querySelector("button[aria-expanded]"));
  assert.equal(row("run").querySelector("[data-command]")!.textContent, "npm run dev|ready");
  await click(row("run").querySelector(`button[aria-label="${formatMsg("agent.background.stop_named", { title: "dev" })}"]`));
  assert.deepEqual(seen.stops, ["run"]);
  await click(host.querySelector("[data-stop-all]"));
  assert.equal(seen.stopAlls, 1, "Stop all reaches commands too");
});

void it("gives a command that no stop reaches no Stop of its own, only Stop all", async () => {
  const seen = publish([], undefined, [{ ...SHELL, id: "run", name: "dev", canStop: false }]);
  const host = await mount(<Pane initial={null} />);
  const row = host.querySelector('[data-task="run"]')!;
  const label = formatMsg("agent.background.stop_named", { title: "dev" });
  assert.equal(row.querySelector(`button[aria-label="${label}"]`), null);
  await click(host.querySelector("[data-stop-all]"));
  assert.equal(seen.stopAlls, 1);
});

void it("lists shell commands and optimizations with subagents, running first, and stops only what it can", async () => {
  const shells: BackgroundShell[] = [
    { ...SHELL, id: "sh-run", name: "npm run dev", startedAt: T0 + 20_000 },
    { ...SHELL, id: "sh-done", state: "done", startedAt: T0 + 1_000, endedAt: T0 + 4_000 },
  ];
  const runs: ChatRun[] = [
    { id: "run-1", name: "Tune the prompt", status: "running", message: null, created_at: new Date(T0 + 10_000).toISOString() },
    { id: "run-0", name: "Old run", status: "success", message: null, created_at: new Date(T0 - 1_000).toISOString() },
  ];
  publish(savedTurn(), undefined, shells);
  const host = await mount(<Pane initial={null} runs={runs} />);
  const ids = (section: string) =>
    [...host.querySelectorAll(`[data-section="${section}"] li`)].map(
      (li) => li.getAttribute("data-task") ?? li.getAttribute("data-subagent"),
    );
  assert.deepEqual(ids("active"), ["sh-run", "run-1", "sa-run"], "running rows, newest first");
  assert.deepEqual(ids("done"), ["sh-done", "sa-stopped", "sa-done", "run-0"], "ended rows, newest first");
  const heading = host.querySelector('[data-section="active"] h3')!;
  assert.ok(heading.textContent!.startsWith(formatMsg("agent.background.running_count", { count: 3 })));
  assert.ok(heading.querySelector("[data-stop-all]"));
  const row = (id: string) => host.querySelector(`[data-task="${id}"]`)!;
  assert.equal(row("sh-run").querySelector("[data-kind]")!.getAttribute("data-kind"), "shell");
  assert.equal(row("run-1").querySelector("[data-kind]")!.getAttribute("data-kind"), "optimization");
  assert.equal(row("sh-done").querySelector("button"), null, "an ended command has no Stop");
  assert.equal(
    row("run-1").querySelector("button")!.getAttribute("aria-label"),
    formatMsg("agent.background.stop_named", { title: "Tune the prompt" }),
  );
  assert.ok(row("sh-run").querySelector("[data-elapsed]"), "a running command shows its live time");
  assert.equal(row("sh-done").querySelector("[data-elapsed]")!.textContent, "3000 ms");
  assert.equal(row("sh-done").querySelector("[data-name]")!.textContent, msg("agent.background.unnamed_shell"));
  assert.equal(row("run-0").querySelector("[data-elapsed]"), null, "an ended run has no end time");
  assert.equal(row("run-0").querySelector("[data-state-label]")!.getAttribute("data-state-label"), "done");
});

void it("only the tasks that a turn started count as its running tasks", () => {
  const live = (id: string) => call(id, { status: "running", endedAt: undefined }, { kind: "subagent" });
  const shell = (id: string, state: "running" | "done") => ({ id, state, startedAt: T0 }) as never;
  const said = (...toolCalls: AgentToolCall[]): AgentMessage => ({ role: "assistant", content: "", toolCalls });
  const old = said(live("sa-old"), call("sh-old"));
  const now = said(live("sa-new"), call("sa-done", {}, { kind: "subagent" }), call("sh-new"), call("sh-done"));
  const source = {
    items: listSubagents([old, now]),
    shells: [shell("sh-old", "running"), shell("sh-new", "running"), shell("sh-done", "done")],
  };
  assert.equal(source.items.length, 3);
  assert.equal(tab.runningTasks(source, [now]), 2);
  assert.equal(tab.runningTasks(source, [old, now]), 4);
  assert.equal(tab.runningTasks(source, []), 0);
});

void it("an empty Background list is unknown until the runs load, and a failed read says so", async () => {
  let retries = 0;
  const list = (loaded: boolean, error: boolean) => (
    <tab.subagentsTab.Body
      ctx={
        {
          chatKey: "chat-1",
          background: { runs: [], loaded, error, refresh: () => (retries += 1) },
        } as never
      }
      tab={registry.openTab(registry.EMPTY_TABS, { kind: "subagents", ref: null, preview: false }).tabs[0]!}
      active
    />
  );
  publish([]);
  const none = formatMsg("artifacts.tab_empty", { tab: msg("agent.background.tab") });
  const waiting = await mount(list(false, false));
  assert.ok(waiting.querySelector(".react-loading-skeleton"));
  assert.ok(!waiting.textContent!.includes(none));
  const failed = await mount(list(false, true));
  assert.ok(failed.textContent!.includes(msg("artifacts.jobs_tab.load_failed")));
  await click(failed.querySelector("button"));
  assert.equal(retries, 1);
  const empty = await mount(list(true, false));
  assert.ok(empty.textContent!.includes(none));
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
    publish(savedTurn());
    for (const initial of [null, "sa-run"]) {
      const before = running();
      await mount(<Pane initial={initial} shown={false} />);
      assert.equal(running(), before, String(initial));
      await mount(<Pane initial={initial} />);
      assert.equal(running(), before + 1, String(initial));
    }
  }));
