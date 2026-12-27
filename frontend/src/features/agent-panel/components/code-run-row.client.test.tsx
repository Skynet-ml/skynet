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
const { CallRow, CodeRunRow } = await import("./CodeRunRow");
const { subagentChildren } = await import("../lib/subagent-calls");
const { endToolCalls } = await import("../lib/pending-tool-calls");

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
const errorMark = (root: Element) => root.querySelector('[role="img"][aria-label]');
/** The panel's row of a turn's first call, with the turn's other calls inside it. */
const panelRow = (calls: AgentToolCall[], pending: string[] = []) => (
  <CallRow
    call={calls[0]!}
    childCalls={subagentChildren([{ role: "assistant", content: "", toolCalls: calls }])}
    pendingApprovalIds={new Set(pending)}
    summaryOf={(c) => c.id}
  />
);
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
    row(script({}, { outcome: { state: "ok", calls: 1, output: ["a+b"] } }), [
      nested("f1", "done"),
    ]),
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
  assert.doesNotMatch(container.textContent!, /const s/);
  await click(code);
  assert.equal(code.getAttribute("aria-expanded"), "true");
  // The code block loads on demand.
  for (let i = 0; i < 100 && !container.textContent!.includes("const s"); i++)
    await React.act(async () => new Promise((done) => setTimeout(done, 20)));
  assert.match(container.textContent!, /const s = `a`;/);
  await unmount();
});

void test("a stopped script says so and is no error", async () => {
  const { container, unmount } = await mount(
    row(script({}, { stopped: true, result: "Stopped." })),
  );
  assert.match(container.textContent!, /Stopped/);
  assert.equal(errorMark(container), null);
  await unmount();
});

void test("a failed script opens to its error", async () => {
  const { container, unmount } = await mount(
    row(
      script(
        { status: "error" },
        { result: "Text for the model", outcome: { state: "error", error: "boom" } },
      ),
    ),
  );
  assert.ok(errorMark(container));
  await click(buttons(container)[0]!);
  assert.match(container.textContent!, /Error/);
  assert.match(container.textContent!, /boom/);
  assert.doesNotMatch(container.textContent!, /Text for the model/);
  await unmount();
});

void test("a declined script says so in the user's words, not the model's", async () => {
  const { container, unmount } = await mount(
    row(
      script(
        { status: "error" },
        { result: "Do not try the call again", outcome: { state: "declined" } },
      ),
    ),
  );
  await click(buttons(container)[0]!);
  assert.match(container.textContent!, /You declined a tool call/);
  assert.doesNotMatch(container.textContent!, /Do not try/);
  await unmount();
});

void test("printed JSON shows parsed, never raw", async () => {
  const output = ['found {"path":"a.py"}\nplain\n{\n  "n": 7\n}', { total: 3 }];
  const { container, unmount } = await mount(
    row(script({}, { result: "model text", outcome: { state: "ok", output, cut: true } })),
  );
  await click(buttons(container)[0]!);
  const text = container.textContent!;
  for (const seen of [/found/, /a\.py/, /plain/, /7/, /3/, /longer than/]) assert.match(text, seen);
  assert.doesNotMatch(text, /[{}]|"path"|model text/);
  await unmount();
});

void test("the panel's row puts a script's calls inside it, and theirs inside them", async () => {
  const deep = { ...nested("deep", "done"), payload: { parentId: "sub" } } as AgentToolCall;
  const sub = { ...nested("sub", "running"), payload: { parentId: "r1", kind: "subagent" } };
  const calls = [script({ status: "running", endedAt: null }), sub as AgentToolCall, deep];
  const { container, unmount } = await mount(panelRow(calls));
  const group = container.querySelector('[role="group"]')!;
  assert.match(group.textContent!, /sub/);
  assert.match(container.textContent!, /1 tool call(?!s)/);
  await unmount();
});

void test("an approval inside a script shows on its own row while the script runs", async () => {
  const calls = [script({ status: "running", endedAt: null }), nested("wait", "running")];
  const waiting = await mount(panelRow(calls, ["wait"]));
  const plain = await mount(panelRow(calls));
  const group = (root: Element) => root.querySelector('[role="group"]')!.textContent!;
  assert.match(group(waiting.container), /approval/i);
  assert.doesNotMatch(group(plain.container), /approval/i);
  await waiting.unmount();
  await plain.unmount();
});

void test("Stop during a script leaves the script and its open call stopped, with no error", async () => {
  const calls = [
    script({ status: "running", endedAt: null }),
    nested("done1", "done"),
    nested("cut1", "running"),
  ];
  const { container, unmount } = await mount(panelRow(endToolCalls(calls, "stopped", 5_000)));
  assert.match(container.textContent!, /Stopped/);
  await click(buttons(container)[0]!);
  const group = container.querySelector('[role="group"]')!;
  assert.match(group.textContent!, /cut1/);
  assert.equal(group.textContent!.match(/Stopped/g)?.length, 1);
  assert.equal(errorMark(container), null);
  await unmount();
});

void test("a script's changes stay below its line after it ends; its reads fold away", async () => {
  const edits = Array.from({ length: 22 }, (_, i) => nested(`edit${i}.`, "done"));
  const { container, unmount } = await mount(
    <CodeRunRow
      call={script()}
      calls={[nested("read0", "done"), ...edits]}
      renderCall={(c) => <ToolCallRow key={c.id} call={c} summary={c.id} />}
      stands={(c) => c.id.startsWith("edit")}
    />,
  );
  const open = container.querySelector('[role="group"]')!.textContent!;
  assert.match(open, /edit21\./);
  assert.match(open, /edit2\./);
  assert.doesNotMatch(open, /edit1\.|read0/, "only the latest twenty stay");
  await click(buttons(container)[0]!);
  assert.match(container.textContent!, /read0/);
  assert.match(container.textContent!, /edit1\./);
  await unmount();
});

void test("the panel draws a script's call as it draws the same call outside a script", async () => {
  const { container, unmount } = await mount(
    <CallRow
      call={script()}
      childCalls={subagentChildren([
        { role: "assistant", content: "", toolCalls: [script(), nested("card1", "done")] },
      ])}
      pendingApprovalIds={new Set()}
      summaryOf={(c) => c.id}
      renderScriptCall={(c) => <div key={c.id} data-card={c.id} />}
      stands={() => true}
    />,
  );
  assert.ok(container.querySelector('[data-card="card1"]'), container.innerHTML);
  await unmount();
});

void test("a script with very many calls shows the exact total and one line for the rest", async () => {
  const outcome = { state: "ok", calls: 1_002, more: { changes: 1_000, reads: 1 } };
  const { container, unmount } = await mount(
    row(script({}, { outcome }), [nested("f1", "done")]),
  );
  assert.match(container.textContent!, /1,002 tool calls/);
  assert.doesNotMatch(container.textContent!, /more/);
  await click(buttons(container)[0]!);
  assert.match(container.textContent!, /and 1,000 more changes · and 1 more call that only read(?!s)/);
  await unmount();
});

void test("a script with no report shows no call count, because it can have made more calls", async () => {
  const calls = [script({ status: "running", endedAt: null }), nested("done1", "done")];
  const lost = [script({ status: "error" }), calls[1]!];
  for (const ended of [endToolCalls(calls, "stopped", 5_000), lost]) {
    const { container, unmount } = await mount(panelRow(ended));
    assert.doesNotMatch(container.textContent!, /tool call/);
    await click(buttons(container)[0]!);
    assert.match(container.textContent!, /done1/);
    await unmount();
  }
  // `close()` knows the exact count of a stopped subagent's script.
  const closed = script({}, { stopped: true, result: "", outcome: { state: "stopped", calls: 150, more: { reads: 149 } } });
  const { container, unmount } = await mount(panelRow([closed, calls[1]!]));
  assert.match(container.textContent!, /150 tool calls/);
  await unmount();
});

void test("a saved script with no exact count shows none, and still names its hidden changes", async () => {
  const outcome = { state: "stopped", more: { changes: 50 } };
  const text = "This script was cut off before it ended. The script made 150 calls that can change something.";
  const saved = [
    script({}, { stopped: true, result: text, outcome }),
    script({}, { stopped: true, outcome: { state: "stopped" } }),
    // A turn that finished without the end of the script.
    script(),
  ];
  for (const [i, call] of saved.entries()) {
    const { container, unmount } = await mount(row(call, [nested("r1", "done")]));
    assert.doesNotMatch(container.textContent!, /tool call/);
    await click(buttons(container)[0]!);
    assert.equal(/and 50 more changes/.test(container.textContent!), i === 0);
    await unmount();
  }
});

void test("a running script counts its rows only while each call has one", async () => {
  const calls = Array.from({ length: 100 }, (_, i) => nested(`f${i}`, "done"));
  const running = script({ status: "running", endedAt: null });
  for (const [n, shown] of [[99, true], [100, false]] as const) {
    const { container, unmount } = await mount(row(running, calls.slice(0, n)));
    assert.equal(/99 tool calls/.test(container.textContent!), shown);
    assert.equal(/tool calls/.test(container.textContent!), shown);
    await unmount();
  }
});

void test("a script that did not run says so, and not that the user declined it", async () => {
  const { container, unmount } = await mount(
    row(script({ status: "error" }, { outcome: { state: "refused", calls: 0 } })),
  );
  await click(buttons(container)[0]!);
  assert.match(container.textContent!, /The code did not run\./);
  assert.doesNotMatch(container.textContent!, /declined/i);
  await unmount();
});

void test("code with a fence in it stays in one block", async () => {
  const code = "/*\n```\n*/\nreturn 1;";
  const { container, unmount } = await mount(
    row(script({}, { arguments: { code } })),
  );
  await click(buttons(container)[0]!);
  await click(buttons(container).find((b) => b.textContent === "Code")!);
  // The markdown parser loads with the first opened code.
  for (let i = 0; i < 100 && !container.querySelector("pre"); i++) {
    await React.act(async () => new Promise((done) => setTimeout(done, 20)));
  }
  const blocks = container.querySelectorAll("pre");
  assert.equal(blocks.length, 1, container.innerHTML);
  assert.ok(blocks[0]!.textContent!.includes(code), blocks[0]!.textContent!);
  await unmount();
});
