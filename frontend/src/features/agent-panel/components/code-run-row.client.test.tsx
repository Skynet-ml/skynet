/*
 * Mounts the row of a code mode script in jsdom.
 * code-run-row.render.test.ts runs this file through jiti inside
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
const { CodeRunRow } = await import("./CodeRunRow");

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

const script = (extra: Partial<AgentToolCall> = {}, payload: Record<string, unknown> = {}) =>
  ({
    id: "r1",
    tool: "run_code",
    reason: "Read three files",
    status: "done",
    startedAt: 1_000,
    endedAt: 3_000,
    payload: {
      kind: "code",
      arguments: { title: "Read three files", code: "const s = `a`;\nreturn s;" },
      ...payload,
    },
    ...extra,
  }) as AgentToolCall;

const nested = (id: string, status: AgentToolCall["status"]) =>
  ({
    id,
    tool: "read_repo_file",
    reason: "",
    status,
    startedAt: 1_000,
    endedAt: status === "running" ? null : 2_000,
    payload: { parentId: "r1", arguments: { path: `${id}.py` } },
  }) as unknown as AgentToolCall;

const row = (call: AgentToolCall, calls: AgentToolCall[] = []) => (
  <CodeRunRow
    call={call}
    calls={calls}
    renderCall={(c) => <ToolCallRow key={c.id} call={c} summary={c.id} />}
  />
);

const buttons = (root: Element) => [...root.querySelectorAll<HTMLButtonElement>("button")];
const click = (node: HTMLElement) => React.act(async () => node.click());

void test("a running script shows its calls that run together, with no click", async () => {
  const calls = [nested("done1", "done"), nested("live1", "running"), nested("live2", "running")];
  const { container, unmount } = await mount(
    row(script({ status: "running", endedAt: null }), calls),
  );
  const group = container.querySelector('[role="group"]')!;
  assert.equal(group.getAttribute("aria-label"), "Tool calls from the code");
  for (const id of ["done1", "live1", "live2"]) assert.match(group.textContent!, new RegExp(id));
  assert.match(container.textContent!, /Running code/);
  assert.match(container.textContent!, /3 tool calls/);
  assert.doesNotMatch(container.textContent!, /return s/);
  await unmount();
});

void test("a long running script keeps each running call and only the latest finished ones", async () => {
  const calls = [
    nested("live0", "running"),
    ...Array.from({ length: 9 }, (_, i) => nested(`old${i}`, "done")),
  ];
  const { container, unmount } = await mount(
    row(script({ status: "running", endedAt: null }), calls),
  );
  const text = container.querySelector('[role="group"]')!.textContent!;
  assert.match(text, /live0/);
  assert.match(text, /old8/);
  assert.doesNotMatch(text, /old2/);
  await unmount();
});

void test("a finished script is one line that opens to its calls, its result and its folded code", async () => {
  const { container, unmount } = await mount(
    row(script({}, { result: "a+b" }), [nested("f1", "done")]),
  );
  assert.match(container.textContent!, /Ran code/);
  assert.match(container.textContent!, /Read three files/);
  assert.match(container.textContent!, /1 tool call(?!s)/);
  await click(buttons(container)[0]!);
  assert.match(container.textContent!, /f1/);
  assert.match(container.textContent!, /a\+b/);
  assert.doesNotMatch(container.textContent!, /"title"|"code"/);
  const code = buttons(container).find((b) => b.textContent === "Code")!;
  assert.equal(code.getAttribute("aria-expanded"), "false");
  await click(code);
  assert.equal(code.getAttribute("aria-expanded"), "true");
  await unmount();
});

void test("a stopped script says so and is no error", async () => {
  const { container, unmount } = await mount(
    row(script({}, { stopped: true, result: "Stopped." })),
  );
  assert.match(container.textContent!, /Stopped/);
  assert.equal(container.querySelector(".text-destructive"), null);
  await unmount();
});

void test("a failed script opens to its error", async () => {
  const { container, unmount } = await mount(row(script({ status: "error" }, { result: "boom" })));
  await click(buttons(container)[0]!);
  assert.match(container.textContent!, /Error/);
  assert.match(container.textContent!, /boom/);
  await unmount();
});
