/*
 * The Subagents tab (SKY-1341) in jsdom. node --test cannot load .tsx, so a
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

function publish(messages: AgentMessage[]): Source {
  const seen: Source = { stops: [], stopAlls: 0 };
  tab.publishSubagents({
    items: listSubagents(messages),
    renderToolCall: (c) => <div data-call={c.id}>{c.reason}</div>,
    isStepCall: () => false,
    formatElapsed: (ms) => `${ms} ms`,
    canStop: () => true,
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
function Pane({ initial }: { initial: string | null }) {
  const [state, setState] = React.useState(() =>
    registry.openTab(registry.EMPTY_TABS, { kind: "subagents", ref: initial, preview: false }),
  );
  const opened = state.tabs[0]!;
  const ctx = { setTabRef: (id: string, ref: string | null) => setState((s) => registry.setTabRef(s, id, ref)) };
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

void it("reads a row's name, model and effort, status, time, calls, activity and report", () => {
  const items = listSubagents(savedTurn());
  assert.deepEqual(
    items.map((i) => i.call.id),
    ["sa-run", "sa-stopped", "sa-done"],
    "newest first",
  );
  const [run, stopped, done] = items.map((i) => tab.subagentInfo(i, T0 + 12_000));
  assert.equal(done!.name, "Find the flaky test");
  assert.equal(done!.model, "gpt-5 · high");
  assert.equal(done!.status, "done");
  assert.equal(done!.elapsedMs, 65_000, "a finished subagent shows its total time");
  assert.deepEqual([done!.settled, done!.total], [1, 1]);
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
  assert.equal(run!.model, "sonnet");
  assert.equal(run!.status, "running");
  assert.equal(run!.elapsedMs, 12_000, "a running subagent shows its live time");
  assert.deepEqual([run!.settled, run!.total], [1, 2]);
  assert.equal(run!.activity, "grep docs");
  assert.equal(run!.report, null);
  const failed = tab.subagentInfo({ call: call("f", { status: "error" }, { kind: "subagent" }), children: [] }, T0);
  assert.equal(failed.status, "failed");
  assert.equal(failed.name, msg("agent.subagents.unnamed"));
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
  const row = active.querySelector('[data-subagent="sa-run"]')!;
  assert.equal(row.querySelector("[data-name]")!.textContent, "Check the docs");
  assert.equal(row.querySelector("[data-model]")!.textContent, "sonnet");
  assert.equal(row.querySelector("[data-tools]")!.textContent!.startsWith("1/2"), true);
  assert.equal(row.querySelector("[data-detail]")!.textContent, "grep docs");
  assert.ok(row.querySelector("[data-elapsed]"));
  const doneRow = done.querySelector('[data-subagent="sa-done"]')!;
  assert.equal(doneRow.querySelector("[data-model]")!.textContent, "gpt-5 · high");
  assert.equal(doneRow.querySelector("[data-detail]")!.textContent, "The flaky test is test_retry.");
  assert.equal(doneRow.querySelector("[data-elapsed]")!.textContent, "65000 ms", "the chat's own format");
  assert.equal(done.querySelector('[data-subagent="sa-stopped"] [data-status="stopped"]') !== null, true);
  assert.equal(done.querySelectorAll("button").length, 2, "an ended subagent has no Stop");

  const stop = [...row.querySelectorAll("button")].find((b) => b.textContent === msg("agent.subagents.stop"));
  await click(stop);
  assert.deepEqual(seen.stops, ["sa-run"]);
  await click(active.querySelector("[data-stop-all]"));
  assert.equal(seen.stopAlls, 1);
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
  assert.equal(header.querySelector("[data-model]")!.textContent, "gpt-5 · high");
  assert.equal(header.querySelector("[data-status-label]")!.getAttribute("data-status-label"), "done");
  await click(host.querySelector("[data-back]"));
  assert.equal(host.querySelector("[data-ref]")!.getAttribute("data-ref"), "");
  assert.ok(host.querySelector('[data-section="active"]'));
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

void it("shows the strip above the composer with counts and Stop all", async () => {
  const seen = publish(savedTurn());
  const host = await mount(<tab.SubagentsStrip />);
  const strip = host.querySelector("[data-subagents-strip]")!;
  assert.ok(strip.textContent!.includes(formatMsg("agent.subagents.summary", { total: 3, working: 1, done: 2 })));
  const opened: unknown[] = [];
  const onOpen = (e: Event) => opened.push((e as CustomEvent).detail);
  window.addEventListener(registry.PANE_TAB_OPEN_EVENT, onOpen);
  await click(strip.querySelector("button"));
  window.removeEventListener(registry.PANE_TAB_OPEN_EVENT, onOpen);
  assert.equal(opened.length, 1);
  await click(strip.querySelector("[data-stop-all]"));
  assert.equal(seen.stopAlls, 1);
  await act(async () => tab.publishSubagents(null));
  assert.equal(host.querySelector("[data-subagents-strip]"), null, "no subagents, no strip");
});
