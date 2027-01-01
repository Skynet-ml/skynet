/*
 * Mounts a script's row in jsdom with the chat panel's own rules for cards and
 * steps, read from GeneralistPanel.tsx, because the whole panel cannot mount here.
 * code-run-panel.render.test.ts runs this file through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import ts from "typescript";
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
const { CallRow } = await import("./CodeRunRow");
const { subagentChildren } = await import("../lib/subagent-calls");
const { isCodeRun } = await import("../lib/code-run");
const { isArtifactTool, isImageGeneration } = await import("../lib/tool-meta");
const { isSetupCardCall } = await import("../lib/tool-results");
const { replacedArtifactCalls } = await import("./ArtifactCard");
const { getToolKind, getToolRenderer } = await import("./tool-renderers");
const { noteText } = await import("./WizardNoteCard");

after(() => dom.window.close());

async function mount(node: React.ReactNode) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => root.render(node));
  return {
    container,
    root,
    unmount: () => React.act(async () => root.unmount()),
  };
}

const panelSource = ts.createSourceFile(
  "GeneralistPanel.tsx",
  readFileSync("src/features/agent-panel/components/GeneralistPanel.tsx", "utf8"),
  ts.ScriptTarget.Latest,
  true,
  ts.ScriptKind.TSX,
);

// Each test asks for the same few callbacks, and one search reads the whole panel.
const compiled = new Map<string, string>();

/** The code of the callback that the panel keeps in a constant. */
function compile(name: string): string {
  let found: ts.Node | undefined;
  const visit = (node: ts.Node): void => {
    if (
      ts.isVariableDeclaration(node) &&
      node.name.getText(panelSource) === name &&
      node.initializer &&
      ts.isCallExpression(node.initializer)
    ) {
      found = node.initializer.arguments[0];
    }
    ts.forEachChild(node, visit);
  };
  visit(panelSource);
  assert.ok(found, `GeneralistPanel has no callback ${name}`);
  return ts.transpileModule(`(${found.getText(panelSource)})`, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.React },
  }).outputText;
}

/** The callback that the panel keeps in a constant, built with these values around it. */
function panelCallback<T>(name: string, scope: Record<string, unknown>): T {
  const code = compiled.get(name) ?? compile(name);
  compiled.set(name, code);
  return new Function(...Object.keys(scope), `return ${code}`)(...Object.values(scope)) as T;
}

type Test = (call: AgentToolCall) => boolean;

/** The panel's rules and its drawing for one turn with these calls. */
function panel(calls: AgentToolCall[]) {
  const messages = [{ role: "assistant" as const, content: "", toolCalls: calls }];
  const subagentCalls = subagentChildren(messages);
  const scope = {
    React,
    RICH_CARD_TOOLS: new Set(["request_folder"]),
    SUBMIT_TOOLS: new Set(["submit_unified_run_optimize_post"]),
    ASK_USER_TOOL: "ask_user",
    REQUEST_DATASET_TOOL: "request_user_dataset",
    REQUEST_LIBRARY_TOOL: "request_library_dataset",
    isArtifactTool,
    isImageGeneration,
    isSetupCardCall,
    isCodeRun,
    isWizardWrite: (tool: string) => tool === "update_wizard_state",
    // As in the panel: a finished write that changed nothing is no step.
    isWizardWriteStep: (call: AgentToolCall) =>
      call.status !== "done" || "job_name" in (call.payload?.arguments as object),
    writeBefore: undefined,
    subagentCalls,
    replacedArtifacts: replacedArtifactCalls(messages, isArtifactTool),
    webChat: false,
    pendingApprovalIds: new Set<string>(),
    subagentStoppable: () => false,
    shellsByCall: new Map(),
    getToolKind,
    getToolRenderer,
    NOTE_TOOL: "remember_for_later",
    noteText,
    CallRow,
    ToolCallRow,
  };
  const isPlainStep = panelCallback<Test>("isPlainStep", scope);
  const isScriptCard = panelCallback<Test>("isScriptCard", { ...scope, isPlainStep });
  const rules = { ...scope, isPlainStep, isScriptCard };
  return {
    isScriptCard,
    isStepCall: panelCallback<Test>("isStepCall", rules),
    draw: panelCallback<(call: AgentToolCall) => React.ReactNode>("renderCall", rules),
  };
}

const run = (status: AgentToolCall["status"] = "done") =>
  ({
    id: "r1",
    tool: "run_code",
    reason: "",
    status,
    startedAt: 1,
    endedAt: status === "running" ? null : 2,
    payload: { kind: "code", arguments: { code: "1" } },
  }) as unknown as AgentToolCall;

const inside = (id: string, tool: string, args: object = {}, result: unknown = { ok: true }) =>
  ({
    id,
    tool,
    reason: "",
    status: "done",
    startedAt: 1,
    endedAt: 2,
    payload: { parentId: "r1", arguments: args, result },
  }) as unknown as AgentToolCall;

const artifact = (id: string, tool: string) =>
  inside(
    id,
    tool,
    { artifact_id: "a1", title: "The plan", kind: "markdown" },
    { artifact: { id: "a1", title: "The plan", kind: "markdown", latest_version: 2 } },
  );

const cards = (root: Element) => root.querySelectorAll("[data-artifact-card]");
const standing = (root: Element) => root.querySelector('[role="group"]');

void test("an artifact that an ended script made stands open as its card", async () => {
  const calls = [run(), artifact("a", "create_artifact")];
  const { draw, isStepCall } = panel(calls);
  const { container, unmount } = await mount(draw(calls[0]!));
  assert.equal(cards(container).length, 1);
  assert.match(container.textContent!, /The plan/);
  assert.equal(isStepCall(calls[0]!), false, "the step group would fold the card away");
  await unmount();
});

void test("a submit, a setup and a request inside a script are cards", () => {
  const setup = { status: "queued", tab: { kind: "setup", ref: null, preview: true } };
  const { isScriptCard } = panel([run()]);
  assert.ok(isScriptCard(inside("s", "submit_unified_run_optimize_post")));
  assert.ok(isScriptCard(inside("f", "request_folder")));
  assert.ok(isScriptCard(inside("t", "start_optimization", {}, setup)));
  assert.ok(!isScriptCard(inside("r", "read_repo_file")));
});

void test("an artifact that a script updates keeps exactly one card", async () => {
  const first = artifact("top", "create_artifact");
  delete first.payload!.parentId;
  const calls = [first, run(), artifact("n", "update_artifact")];
  const { draw } = panel(calls);
  const { container, unmount } = await mount(
    <>
      {draw(calls[0]!)}
      {draw(calls[1]!)}
    </>,
  );
  assert.equal(cards(container).length, 1);
  await unmount();
});

void test("each change stays below an ended script, and a read does not", async () => {
  const stands = async (tool: string) => {
    const calls = [run(), inside("k", tool, { path: "p" })];
    const { container, unmount } = await mount(panel(calls).draw(calls[0]!));
    const shown = standing(container) !== null;
    await unmount();
    return shown;
  };
  for (const tool of [
    "Edit",
    "edit_workspace_file",
    "write_workspace_file",
    "write_scratch_file",
    "change_setting",
    "delete_artifacts",
    "terminal_run",
    "a_connector_tool",
  ]) {
    assert.ok(await stands(tool), `${tool} folded away`);
  }
  for (const tool of ["read_repo_file", "web_search", "check_setup", "terminal_read"]) {
    assert.ok(!(await stands(tool)), `${tool} stands`);
  }
});

void test("a script counts only the calls that the chat shows, while it runs and after it ends", async () => {
  const hidden = {
    "a replaced artifact": [artifact("a1", "create_artifact"), artifact("a2", "update_artifact")],
    "a write that changed nothing": [
      inside("w1", "update_wizard_state", {}, { wizard_state: {} }),
      inside("w2", "update_wizard_state", { job_name: "x" }, { wizard_state: { job_name: "x" } }),
    ],
    "a note that failed with no text": [
      inside("n1", "remember_for_later", { note: "x" }, { error: "x" }),
      inside("n2", "remember_for_later", {}, { wizard_state: { screen_notes: [{ note: "y" }] } }),
    ],
  };
  for (const [name, pair] of Object.entries(hidden)) {
    const reads = [inside("q1", "read_repo_file"), inside("q2", "read_repo_file")];
    const ended = run();
    // The backend opened a row for all four calls, and it kept three searches back.
    ended.payload!.outcome = { state: "ok", calls: 7, more: { reads: 3 } };
    for (const [script, count] of [
      [run("running"), 3],
      [ended, 6],
    ] as const) {
      const { container, unmount } = await mount(panel([script, ...pair, ...reads]).draw(script));
      const shown = new RegExp(`(?<!\\d)${count} tool calls`);
      assert.match(container.textContent!, shown, `${name}, ${script.status}`);
      await unmount();
    }
  }
});

const errorMark = (root: Element) => root.querySelector('[role="img"][aria-label]');
const open = (root: Element) =>
  React.act(async () => root.querySelector<HTMLButtonElement>("button")!.click());
/** A write that changed nothing, which the chat draws nothing for. */
const nothing = (id: string) => inside(id, "update_wizard_state", {}, { wizard_state: {} });
const reads = (count: number) =>
  Array.from({ length: count }, (_, i) => inside(`q${i}`, "read_repo_file", { path: `f${i}` }));

void test("a running script at the limit shows no count, also when the chat draws fewer calls", async () => {
  // The backend can hide the next call from here on, whatever this chat draws.
  for (const [count, shown] of [
    [98, true],
    [99, false],
  ] as const) {
    const calls = [run("running"), nothing("w1"), ...reads(count)];
    const { container, unmount } = await mount(panel(calls).draw(calls[0]!));
    assert.equal(/98 tool calls/.test(container.textContent!), shown);
    assert.equal(/tool call/.test(container.textContent!), shown);
    await unmount();
  }
});

void test("a call that draws nothing takes no place among the latest calls", async () => {
  const calls = [run("running"), ...reads(7), nothing("w1"), nothing("w2")];
  const { container, unmount } = await mount(panel(calls).draw(calls[0]!));
  const group = standing(container)!;
  assert.equal(group.children.length, 6);
  assert.doesNotMatch(group.textContent!, /f0/);
  await unmount();
});

void test("calls that draw nothing leave no empty group, while the script runs and when it is open", async () => {
  for (const status of ["running", "done"] as const) {
    const script = run(status);
    script.payload!.outcome = { state: "ok", calls: 1, output: ["printed"] };
    const { container, unmount } = await mount(panel([script, nothing("w1")]).draw(script));
    assert.equal(standing(container), null, status);
    await open(container);
    assert.equal(standing(container), null, `${status}, open`);
    await unmount();
  }
});

void test("an ended script shows each call once and names only the kinds of calls that have no row", async () => {
  const calls = [inside("e1", "Edit", { file_path: "edited.py" }), ...reads(1)];
  for (const [more, text] of [
    [undefined, null],
    [{ changes: 2 }, "and 2 more changes"],
    [{ reads: 2 }, "and 2 more calls that only read"],
  ] as const) {
    const script = run();
    script.payload!.outcome = { state: "ok", calls: 4, more };
    const { container, unmount } = await mount(panel([script, ...calls]).draw(script));
    await open(container);
    const line = [...container.querySelectorAll("div.opacity-70")].map((el) => el.textContent);
    assert.deepEqual(line, text ? [text] : []);
    const groups = [...container.querySelectorAll('[role="group"]')];
    assert.deepEqual(groups.map((el) => el.children.length), [1, 1]);
    await unmount();
  }
});

/** A note that the agent kept itself, with no script around it. */
function note(result: unknown, status: AgentToolCall["status"] = "done") {
  const call = inside("n1", "remember_for_later", { note: "sent" }, result);
  delete call.payload!.parentId;
  return { ...call, status, endedAt: status === "running" ? null : 2 } as AgentToolCall;
}
const kept = { wizard_state: { screen_notes: [{ note: "older" }, { note: "Use the small model" }] } };

void test("a note outside a script has its row while it runs", async () => {
  const call = note(undefined, "running");
  const { container, unmount } = await mount(panel([call]).draw(call));
  assert.notEqual(container.textContent, "");
  assert.equal(errorMark(container), null);
  await unmount();
});

void test("a note outside a script shows what was kept, or why it was refused", async () => {
  const refusal = "The note is empty.";
  for (const [call, text, failed] of [
    [note(kept), "Use the small model", false],
    [note(refusal), refusal, true],
    [note(refusal, "error"), refusal, true],
    [note(kept, "error"), "Use the small model", true],
  ] as const) {
    const { container, unmount } = await mount(panel([call]).draw(call));
    assert.ok(container.textContent!.includes(text), container.innerHTML);
    assert.doesNotMatch(container.textContent!, /older|sent/);
    const label = errorMark(container)?.getAttribute("aria-label") ?? "";
    assert.equal(label !== "", failed, `${text}, ${call.status}`);
    await unmount();
  }
});

void test("a finished note outside a script with nothing to say has no row", async () => {
  for (const result of [{ error: "x" }, " ", undefined]) {
    const call = note(result);
    assert.equal(panel([call]).draw(call), null);
  }
});

void test("a card stays open before very many later changes", async () => {
  const edits = Array.from({ length: 25 }, (_, i) => inside(`e${i}`, "Edit", { file_path: `f${i}` }));
  const calls = [run(), artifact("a", "create_artifact"), ...edits];
  const { container, unmount } = await mount(panel(calls).draw(calls[0]!));
  assert.equal(cards(container).length, 1);
  await unmount();
});

void test("a card stays mounted while the script's calls move on", async () => {
  const read = (i: number) => inside(`q${i}`, "read_repo_file", { path: `f${i}` });
  const after = (count: number) => {
    const reads = Array.from({ length: count }, (_, i) => read(i + 1));
    const calls = [run("running"), read(0), artifact("a", "create_artifact"), ...reads];
    return panel(calls).draw(calls[0]!);
  };
  const { container, root, unmount } = await mount(after(2));
  const card = cards(container)[0];
  assert.ok(card);
  await React.act(async () => root.render(after(8)));
  assert.ok(cards(container)[0] === card, "the card mounted again");
  await unmount();
});

void test("every tool that the backend lists as read-only has a reading kind", () => {
  const agents = "../backend/core/service_gateway/agents/";
  const names = (file: string, start: string) => {
    const text = readFileSync(agents + file, "utf8");
    const list = text.slice(text.indexOf(start));
    return [...list.slice(0, list.indexOf("}")).matchAll(/"(\w+)"/g)].map((m) => m[1]!);
  };
  const tools = [
    ...names("read_only_tools.py", "READ_ONLY_TOOLS ="),
    ...names("github_mcp.py", "READ_TOOLS ="),
  ];
  assert.ok(tools.length > 35, `only ${tools.length} names found`);
  const wrong = tools.filter((tool) => !["read", "search", "check"].includes(getToolKind(tool)));
  assert.deepEqual(wrong, []);
});

void test("a message to the user stands open as Markdown, and a refused one is a row", async () => {
  const sent = (status: AgentToolCall["status"]) =>
    ({ ...run(status), tool: "send_to_user", payload: { arguments: { message: "Build **done**" } } }) as AgentToolCall;
  for (const status of ["running", "done"] as const) {
    const { draw, isStepCall } = panel([sent(status)]);
    const { container, unmount } = await mount(draw(sent(status)));
    assert.match(container.textContent!, /Build/);
    assert.equal(container.querySelector("button"), null, "nothing folds the message");
    assert.equal(isStepCall(sent(status)), false);
    await unmount();
  }
  const { draw } = panel([sent("error")]);
  const { container, unmount } = await mount(draw(sent("error")));
  assert.ok(container.querySelector("button"));
  await unmount();
});
