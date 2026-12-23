/*
 * Mounts tool call rows in jsdom: each kind of tool opens to its own card.
 * tool-call-row.render.test.ts runs this file through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { AgentToolCall } from "@/shared/ui/agent/types";
// The row's imports reach a stylesheet that Node cannot load.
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
  Node: dom.window.Node,
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: (cb: FrameRequestCallback) => setTimeout(() => cb(0), 0),
  cancelAnimationFrame: (id: number) => clearTimeout(id),
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

const { createRoot } = await import("react-dom/client");
const { ToolCallRow } = await import("./ToolCallRow");
const { EntryRow } = await import("./EntryRow");

after(() => dom.window.close());

async function mount(node: React.ReactNode) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => root.render(node));
  return {
    container,
    unmount: () => React.act(async () => root.unmount()),
  };
}

const click = (el: Element | null | undefined) =>
  React.act(async () => {
    assert.ok(el, "the element exists");
    el.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
  });

const call = (tool: string, payload: Record<string, unknown>, status: AgentToolCall["status"] = "done"): AgentToolCall => ({
  id: `${tool}-1`,
  tool,
  reason: "",
  status,
  startedAt: 0,
  endedAt: 1,
  payload,
});

/** Mount a row and open it, as the user's click does. */
async function open(c: AgentToolCall) {
  const view = await mount(<ToolCallRow call={c} />);
  await click(view.container.querySelector("button"));
  return view;
}

const noJson = (text: string) => assert.doesNotMatch(text, /[{}"]/, text);

void test("a read opens to its path chip and its excerpt, folded past twelve lines", async () => {
  const body = Array.from({ length: 15 }, (_, i) => `line ${i + 1}`).join("\n");
  const view = await open(call("Read", { kind: "file_read", arguments: { file_path: "src/a.ts" }, result: body }));
  const card = view.container.querySelector("[data-testid=tool-native-read]");
  assert.ok(card, view.container.innerHTML);
  assert.match(card.textContent ?? "", /src\/a\.ts/);
  assert.match(card.querySelector("pre")?.textContent ?? "", /line 12$/);
  const more = [...card.querySelectorAll("button")].find((b) => b.textContent === "Show 3 more lines");
  assert.ok(more, card.innerHTML);
  await click(more);
  assert.match(card.querySelector("pre")?.textContent ?? "", /line 15$/);
  noJson(view.container.textContent ?? "");
  await view.unmount();
});

void test("an edit opens to its diff, a search to its result list, a web search to its hit titles", async () => {
  const edit = await open(
    call("Edit", { kind: "file_change", arguments: { file_path: "a.py", old_string: "old", new_string: "new" } }),
  );
  const lines = [...edit.container.querySelectorAll("pre div")].map((l) => l.textContent);
  assert.deepEqual(lines, ["@@ -1,1 +1,1 @@", "-old", "+new"]);
  await edit.unmount();

  const results = Array.from({ length: 10 }, (_, i) => `src/f${i}.ts`).join("\n");
  const search = await open(call("Grep", { kind: "file_read", arguments: { pattern: "TODO", path: "src" }, result: results }));
  const card = search.container.querySelector("[data-testid=tool-native-search]");
  assert.ok(card);
  assert.equal(card.querySelectorAll("li").length, 8);
  await click([...card.querySelectorAll("button")].find((b) => b.textContent === "Show more"));
  assert.equal(card.querySelectorAll("li").length, 10);
  await search.unmount();

  const empty = await open(call("Glob", { kind: "file_read", arguments: { pattern: "*.md" }, result: "" }));
  assert.match(empty.container.textContent ?? "", /No results/);
  await empty.unmount();

  const web = await open(
    call("WebSearch", {
      kind: "web_search",
      arguments: { query: "skynet" },
      result: 'Links: [{"title":"Skynet docs","url":"https://docs.example.test/a"}]\n\nThe answer is here.',
    }),
  );
  const answer = web.container.querySelector("[data-testid=tool-native-web] pre");
  assert.equal(answer?.textContent, "The answer is here.");
  assert.equal(answer?.getAttribute("dir"), "auto", "an answer follows its own language direction");
  assert.match(answer?.className ?? "", /whitespace-pre-wrap/);
  const link = web.container.querySelector("[data-testid=tool-native-web] a");
  assert.equal(link?.textContent, "Skynet docs");
  assert.equal(link?.getAttribute("rel"), "noopener noreferrer");
  noJson(web.container.querySelector("[data-testid=tool-native-web]")?.textContent ?? "");
  await web.unmount();
});

void test("a to-do list opens to a checklist and a subagent to a nested card with its status", async () => {
  const todo = await open(
    call("TodoWrite", {
      kind: "other",
      arguments: {
        todos: [
          { content: "Plan", status: "completed", activeForm: "Planning" },
          { content: "Build", status: "in_progress", activeForm: "Building" },
        ],
      },
      result: "Todos have been modified successfully",
    }),
  );
  const items = [...todo.container.querySelectorAll("li")];
  assert.deepEqual(
    items.map((li) => li.getAttribute("data-status")),
    ["completed", "in_progress"],
  );
  assert.doesNotMatch(todo.container.textContent ?? "", /modified successfully|activeForm/);
  await todo.unmount();

  const sub = await open(
    call("Task", {
      kind: "subagent",
      arguments: { description: "Find the bug", prompt: "Look in src", subagent_type: "Explore" },
      result: "Found it in a.ts",
    }),
  );
  const card = sub.container.querySelector("[data-testid=tool-native-subagent]");
  assert.match(card?.textContent ?? "", /Find the bug.*Explore.*Done.*Look in src/);
  assert.match(sub.container.textContent ?? "", /Found it in a\.ts/);
  await sub.unmount();

  const stopped = await open(
    call("subagent", {
      kind: "subagent",
      arguments: { description: "Find the bug", prompt: "Look in src" },
      result: "Stopped by the user",
      stopped: true,
    }),
  );
  const stoppedCard = stopped.container.querySelector("[data-testid=tool-native-subagent]")?.textContent ?? "";
  assert.match(stoppedCard, /Stopped/);
  assert.doesNotMatch(stoppedCard, /Done/);
  await stopped.unmount();
});

void test("an MCP tool and an unknown tool show nested arguments and JSON results as key/value rows", async () => {
  const mcp = await open(
    call("mcp__github__create_issue", {
      kind: "mcp_tool",
      arguments: { title: "Bug", meta: { labels: ["a", "b"], owner: { name: "o" } }, items: [{ id: 1 }, { id: 2 }] },
      result: '{"number": 7, "state": {"open": true}}',
    }),
  );
  const text = mcp.container.textContent ?? "";
  assert.match(mcp.container.querySelector("[data-testid=tool-native-mcp]")?.textContent ?? "", /github · create_issue/);
  assert.match(text, /labelsa, b/);
  assert.match(text, /ownerNameo/);
  assert.match(text, /number7stateopenYes/);
  noJson(text);
  await mcp.unmount();

  const other = await open(call("frobnicate", { kind: "other", arguments: { deep: { a: { b: 1 } } }, result: "done" }));
  assert.match(other.container.textContent ?? "", /deepab1/);
  noJson(other.container.textContent ?? "");
  await other.unmount();
});

void test("a JSON text result wraps long values, folds a long list behind Show more and keeps a copy button", async () => {
  const long = `start ${"word ".repeat(80)}end`;
  const raw = JSON.stringify({ note: long, items: Array.from({ length: 25 }, (_, i) => ({ row: i + 1 })) });
  const view = await open(call("mcp__db__query", { kind: "mcp_tool", arguments: {}, result: raw }));
  const note = [...view.container.querySelectorAll("dd")].find((dd) => dd.textContent?.startsWith("start"));
  assert.equal(note?.textContent, long, "the whole value shows");
  assert.doesNotMatch(note.className, /\btruncate\b/);
  assert.match(note.className, /whitespace-pre-wrap/);
  assert.ok(view.container.querySelector("button[aria-label=Copy]"), "the raw text keeps a copy button");
  const ids = () => [...view.container.querySelectorAll("dt")].filter((dt) => dt.textContent === "row").length;
  assert.equal(ids(), 20);
  await click([...view.container.querySelectorAll("button")].find((b) => b.textContent === "Show more"));
  assert.equal(ids(), 25);
  await view.unmount();
});

void test("a JSON object result with many keys folds behind Show more", async () => {
  const raw = JSON.stringify(Object.fromEntries(Array.from({ length: 25 }, (_, i) => [`key${i + 1}`, i + 1])));
  const view = await open(call("mcp__gh__issue", { kind: "mcp_tool", arguments: {}, result: raw }));
  const keys = () => [...view.container.querySelectorAll("dt")].filter((dt) => dt.textContent?.startsWith("key")).length;
  assert.equal(keys(), 20);
  await click([...view.container.querySelectorAll("button")].find((b) => b.textContent === "Show more"));
  assert.equal(keys(), 25);
  await view.unmount();
});

void test("a nested value in an approval row wraps in full, never cuts", async () => {
  const long = `start ${"word ".repeat(80)}end`;
  const view = await mount(
    <dl>
      <EntryRow argKey="change" value={{ message: long }} />
    </dl>,
  );
  const dd = [...view.container.querySelectorAll("dd")].find((d) => d.textContent === long);
  assert.ok(dd, view.container.innerHTML);
  assert.doesNotMatch(dd.className, /\btruncate\b/);
  assert.match(dd.className, /break-words/);
  await view.unmount();
});

void test("a running command shows its live time, and an ended one does not", async () => {
  const command = { kind: "command", arguments: { command: "pytest -q" } };
  const running = await mount(
    <ToolCallRow call={{ ...call("Bash", command, "running"), startedAt: Date.now() - 125_000, endedAt: null }} />,
  );
  assert.match(running.container.textContent ?? "", /2m 05s/);
  await running.unmount();
  const ended = await mount(<ToolCallRow call={{ ...call("Bash", command), startedAt: 1, endedAt: 125_001 }} />);
  assert.doesNotMatch(ended.container.textContent ?? "", /2m 05s/);
  await ended.unmount();
});
