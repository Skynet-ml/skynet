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
const { msg } = await import("@/shared/lib/messages");
const { ExactRow } = await import("./ExactRow");
const { SubagentItemsContext } = await import("./AgentToolBody");
const { listBackgroundShells } = await import("@/features/artifacts/lib/background-tasks");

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
  const answer = web.container.querySelector("[data-testid=tool-native-web] p");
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
  assert.match(card?.textContent ?? "", /^DoneTaskLook in srcResultFound it in a\.ts$/);
  assert.doesNotMatch(sub.container.textContent ?? "", /Explore/, "the agent type does not show");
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
  assert.match(text, /Labelsa, b/);
  assert.match(text, /OwnerNameo/);
  assert.match(text, /Number7StateOpenYes/);
  noJson(text);
  await mcp.unmount();

  const other = await open(call("frobnicate", { kind: "other", arguments: { deep: { a: { b: 1 } } }, result: "done" }));
  assert.match(other.container.textContent ?? "", /DeepAB1/);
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
  assert.ok(view.container.querySelector("button[aria-label=Copy]"), "the raw text keeps a copy button");
  const ids = () => [...view.container.querySelectorAll("dt")].filter((dt) => dt.textContent === "Row").length;
  assert.equal(ids(), 20);
  await click([...view.container.querySelectorAll("button")].find((b) => b.textContent === "Show more"));
  assert.equal(ids(), 25);
  await view.unmount();
});

void test("a JSON object result with many keys folds behind Show more", async () => {
  const raw = JSON.stringify(Object.fromEntries(Array.from({ length: 25 }, (_, i) => [`key${i + 1}`, i + 1])));
  const view = await open(call("mcp__gh__issue", { kind: "mcp_tool", arguments: {}, result: raw }));
  const keys = () => [...view.container.querySelectorAll("dt")].filter((dt) => dt.textContent?.startsWith("Key")).length;
  assert.equal(keys(), 20);
  await click([...view.container.querySelectorAll("button")].find((b) => b.textContent === "Show more"));
  assert.equal(keys(), 25);
  await view.unmount();
});

void test("a nested value in an approval row wraps in full, never cuts", async () => {
  const long = `start ${"word ".repeat(80)}end`;
  const view = await mount(
    <dl>
      <ExactRow argKey="change" value={{ message: long }} />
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

/** A Claude Code background agent: its call ends at the launch, its report is the text it wrote last. */
const backgroundAgent = (over: Record<string, unknown> = {}): AgentToolCall => ({
  ...call("Agent", {
    kind: "subagent",
    background: true,
    backgroundEnd: "completed",
    backgroundEndedAt: 19_000,
    arguments: { description: "Audit the parser", prompt: "Read `parse.ts`.", subagent_type: "general-purpose" },
    result: "Async agent launched successfully.\nagentId: a1b2c3 (internal ID)\noutput_file: /tmp/a.out",
    transcript: [
      { kind: "text", text: "I will read the file.", tools: 0, at: 1, end: 2 },
      { kind: "text", text: "The parser drops the last line.", tools: 1, at: 3, end: 4 },
    ],
    ...over,
  }),
  id: "toolu_agent",
});

/** Mount a row beside the chat's subagents and open it. */
async function openWith(c: AgentToolCall, agents: AgentToolCall[]) {
  const view = await mount(
    <SubagentItemsContext.Provider value={agents.map((agent) => ({ call: agent, children: [] }))}>
      <ToolCallRow call={c} />
    </SubagentItemsContext.Provider>,
  );
  await click(view.container.querySelector("button"));
  return view;
}

void test("a background subagent shows its state, task, steps and own report, with Open at the foot", async () => {
  let opened = 0;
  const view = await mount(
    <ToolCallRow call={backgroundAgent()} nested={<div>{"Read parse.ts"}</div>} onOpen={() => opened++} />,
  );
  await click(view.container.querySelector("button"));
  const card = view.container.querySelector("[data-testid=tool-native-subagent]");
  const text = card?.textContent ?? "";
  assert.match(text, /^DoneTask.*parse\.ts.*StepsRead parse\.tsResultThe parser drops the last line\.$/);
  assert.doesNotMatch(view.container.textContent ?? "", /general-purpose|launched successfully|output_file/);
  const link = view.container.querySelector("button[aria-label^='Open subagent']");
  assert.ok(link && card);
  assert.ok(card.compareDocumentPosition(link) & dom.window.Node.DOCUMENT_POSITION_FOLLOWING, "Open is after the body");
  await click(link);
  assert.equal(opened, 1);
  await view.unmount();
});

void test("a subagent's row marks a follow-up, and a first task has no mark", async () => {
  const row = (args: Record<string, unknown>) =>
    mount(<ToolCallRow call={call("subagent", { kind: "subagent", arguments: { task: "Go", ...args } })} />);
  const [first, next] = [await row({ helper: null }), await row({ helper: "0123456789ab" })];
  assert.doesNotMatch(first.container.textContent ?? "", /Follow-up/);
  assert.match(next.container.textContent ?? "", /Follow-up/);
  await first.unmount();
  await next.unmount();
});

void test("a tagged model that got no subagent looks failed, with its name, its logo and the reason", async () => {
  for (const reason of ["credit", "not_started", "plan", "start"] as const) {
    const payload = { kind: "subagent", arguments: { model: "openai/gpt-6", task: "Look" }, startFailure: reason };
    const row = await mount(<ToolCallRow call={call("subagent", payload, "error")} />);
    const text = row.container.textContent ?? "";
    assert.ok(text.includes(msg(`agent.subagent.start_failure.${reason}`)), text);
    assert.match(text, /gpt-6/i);
    const failed = msg("auto.features.agent.panel.components.toolcallrow.literal.7");
    assert.ok(row.container.querySelector(`[role="img"][aria-label="${failed}"]`), row.container.innerHTML);
    // The first child of the model's chip holds its logo.
    assert.ok(row.container.querySelector("[data-model] > span.inline-flex"));
    await row.unmount();
  }
});

void test("a subagent without a report says so", async () => {
  const running = await open(backgroundAgent({ backgroundEnd: undefined, transcript: [] }));
  assert.match(running.container.textContent ?? "", /WorkingTask.*ResultNo result yet/);
  await running.unmount();
  const lost = await open(backgroundAgent({ transcript: [] }));
  assert.match(lost.container.textContent ?? "", /DoneTask.*ResultThe result did not reach this chat/);
  await lost.unmount();
  const data = await open(call("subagent", { kind: "subagent", arguments: { prompt: "Go" }, result: { filesRead: 3 } }));
  assert.match(data.container.textContent ?? "", /DoneTaskGoResultFiles read3$/);
  await data.unmount();
});

void test("a wait shows each agent's name, state and whole report", async () => {
  const wait = call("TaskOutput", {
    kind: "other",
    arguments: { task_id: "a1b2c3", block: true, timeout: 50_000 },
    result:
      "<retrieval_status>success</retrieval_status>\n\n<task_id>a1b2c3</task_id>\n\n<task_type>local_agent</task_type>\n\n<status>completed</status>",
  });
  const view = await openWith(wait, [backgroundAgent()]);
  const text = view.container.querySelector("[data-testid=tool-native-agents]")?.textContent ?? "";
  assert.equal(text, "DoneThe parser drops the last line.");
  assert.doesNotMatch(view.container.textContent ?? "", /50000|retrieval/i);
  await view.unmount();

  const skynet = await openWith(
    call("wait_agent", { kind: "other", arguments: { timeout_seconds: 50 }, result: "" }),
    [backgroundAgent()],
  );
  assert.match(skynet.container.textContent ?? "", /Audit the parser.*DoneThe parser drops the last line\.$/);
  await skynet.unmount();

  const shell = await open(
    call("TaskOutput", {
      kind: "other",
      arguments: { task_id: "b1", block: true },
      result: "<task_id>b1</task_id>\n<task_type>local_bash</task_type>\n<status>completed</status>\n<output>\nall good\n</output>",
    }),
  );
  assert.match(shell.container.textContent ?? "", /all good/);
  assert.doesNotMatch(shell.container.textContent ?? "", /<\w+>/, "the tags do not show");
  await shell.unmount();
});

void test("a lost agent says so with its reason, and a wait's own result wins over lost", async () => {
  const lost = backgroundAgent({ backgroundEnd: "lost", backgroundReason: "cli_closed" });
  const row = await mount(<ToolCallRow call={lost} />);
  await click(row.container.querySelector("button"));
  const body = row.container.querySelector('[data-testid="tool-native-subagent"]');
  assert.equal(body?.querySelector('[data-state-label="lost"]')?.textContent, msg("agent.subagents.status.lost"));
  assert.equal(body?.querySelector("[data-reason]")?.textContent, msg("agent.background.reason.cli_closed"));
  assert.match(body?.textContent ?? "", new RegExp(msg("agent.subagent.result_unavailable")));
  await row.unmount();

  const wait = (result: string) =>
    call("TaskOutput", { kind: "other", arguments: { task_id: "a1b2c3", block: true }, result });
  const silent = await openWith(wait(""), [lost]);
  const waited = silent.container.querySelector("[data-testid=tool-native-agents]");
  assert.ok(waited?.querySelector('[data-state-label="lost"]'), silent.container.innerHTML);
  assert.equal(waited?.querySelector("[data-reason]")?.textContent, msg("agent.background.reason.cli_closed"));
  await silent.unmount();
  const told = await openWith(
    wait("<task_id>a1b2c3</task_id>\n<task_type>local_agent</task_type>\n<status>completed</status>\n<output>\nAll good.\n</output>"),
    [lost],
  );
  assert.ok(told.container.querySelector('[data-state-label="done"]'), told.container.innerHTML);
  assert.equal(told.container.querySelector("[data-reason]"), null, "the reason belongs to the state that lost");
  assert.match(told.container.textContent ?? "", /All good\./);
  await told.unmount();
});

/** What a closed row says of its background work: the state's words, then the reason. */
const mark = (el: Element) => [
  el.querySelector("[data-state-label]")?.textContent ?? null,
  el.querySelector("[data-reason]")?.textContent ?? null,
];

void test("a subagent that waits for memory says so in place of its state, and never after its end", async () => {
  const label = async (over: Record<string, unknown>, top: Partial<AgentToolCall> = {}) => {
    const row = await mount(<ToolCallRow call={{ ...backgroundAgent({ waiting: true, ...over }), ...top }} />);
    const labels = [...row.container.querySelectorAll("[data-state-label]")].map((el) => el.textContent);
    await row.unmount();
    return labels;
  };
  const waiting = [msg("agent.subagent.waiting_memory")];
  assert.deepEqual(await label({ backgroundEnd: undefined, backgroundEndedAt: undefined }), waiting, "after a reload");
  assert.deepEqual(await label({ background: false, backgroundEnd: undefined }, { status: "running", endedAt: null }), waiting);
  assert.deepEqual(await label({}), [msg("agent.subagents.status.done")]);
  assert.deepEqual(await label({ backgroundEnd: "lost" }, { status: "error" }), [msg("agent.subagents.status.lost")]);
});

void test("a command that its CLI left says so on the closed row, and keeps its last output", async () => {
  const left = call("commandExecution", {
    kind: "command",
    arguments: { command: "npm test" },
    result: "",
    background: true,
    backgroundEnd: "lost",
    backgroundReason: "cli_closed",
    backgroundOutput: "12 tests passed so far",
  });
  const view = await mount(<ToolCallRow call={left} />);
  assert.deepEqual(mark(view.container), [
    msg("agent.subagents.status.lost"),
    msg("agent.background.reason.cli_closed"),
  ]);
  await click(view.container.querySelector("button"));
  assert.match(view.container.textContent ?? "", /12 tests passed so far/);
  await view.unmount();
});

void test("a closed background row shows the same state and reason as the Background tab", async () => {
  const ends = { completed: "done", failed: "failed", cancelled: "stopped", lost: "lost" } as const;
  const shell = (over: Record<string, unknown>) =>
    call("Bash", {
      kind: "command",
      arguments: { command: "npm run dev", run_in_background: true },
      result: "Command running in background with ID: b1",
      ...over,
    });
  for (const [end, state] of Object.entries(ends)) {
    const reason = end === "lost" ? { backgroundReason: "time_limit" } : {};
    const expected = [
      msg(`agent.subagents.status.${state}`),
      end === "lost" ? msg("agent.background.reason.time_limit") : null,
    ];
    const agent = await mount(<ToolCallRow call={backgroundAgent({ backgroundEnd: end, ...reason })} />);
    assert.deepEqual(mark(agent.container), expected, `subagent ${end}`);
    await agent.unmount();
    const c = shell({ backgroundEnd: end, ...reason });
    const [listed] = listBackgroundShells([{ role: "assistant", content: "", toolCalls: [c] }]);
    const row = await mount(<ToolCallRow call={c} shell={listed} />);
    assert.deepEqual(mark(row.container), expected, `shell ${end}`);
    await row.unmount();
  }
  const halted = await mount(<ToolCallRow call={backgroundAgent({ backgroundEnd: undefined, stopped: true })} />);
  assert.deepEqual(mark(halted.container), [msg("agent.subagents.status.stopped"), null]);
  await halted.unmount();
  const foreground = call("subagent", { kind: "subagent", arguments: { prompt: "Go" }, stopped: true });
  const cut = await mount(<ToolCallRow call={foreground} />);
  assert.deepEqual(mark(cut.container), [msg("agent.subagents.status.stopped"), null]);
  await cut.unmount();
  // The app closed while a subagent worked: its call is an error, but the subagent did not fail.
  const closed = { ...foreground, status: "error" as const, endedAt: foreground.startedAt };
  closed.payload = { kind: "subagent", backgroundEnd: "lost", backgroundReason: "app_closed", result: "Closed." };
  const gone = await mount(<ToolCallRow call={closed} />);
  assert.deepEqual(mark(gone.container), [
    msg("agent.subagents.status.lost"),
    msg("agent.background.reason.app_closed"),
  ]);
  const failedLabel = msg("auto.features.agent.panel.components.toolcallrow.literal.7");
  assert.ok(!gone.container.textContent!.includes(failedLabel), gone.container.textContent!);
  await gone.unmount();

  const running = shell({});
  const [listed] = listBackgroundShells([{ role: "assistant", content: "", toolCalls: [running] }]);
  for (const node of [
    <ToolCallRow key="s" call={running} shell={listed} />,
    <ToolCallRow key="a" call={backgroundAgent({ backgroundEnd: undefined })} />,
  ]) {
    const view = await mount(node);
    assert.deepEqual(mark(view.container), [msg("agent.subagent.background"), null]);
    await view.unmount();
  }

  // An old chat saved no end; only a later read by the agent tells it.
  const read = { ...call("BashOutput", { arguments: { bash_id: "b1" }, result: "<status>completed</status>" }), id: "r" };
  const [ended] = listBackgroundShells([{ role: "assistant", content: "", toolCalls: [running, read] }]);
  const old = await mount(<ToolCallRow call={running} shell={ended} />);
  assert.deepEqual(mark(old.container), [msg("agent.subagents.status.done"), null]);
  await old.unmount();

  // The read tells a real end, so the reason of the older lost end does not show.
  const left = shell({ backgroundEnd: "lost", backgroundReason: "time_limit" });
  const [told] = listBackgroundShells([{ role: "assistant", content: "", toolCalls: [left, read] }]);
  const found = await mount(<ToolCallRow call={left} shell={told} />);
  assert.deepEqual(mark(found.container), [msg("agent.subagents.status.done"), null]);
  await found.unmount();
});

void test("an open command row shows the newest output and the exit code that the Background tab shows", async () => {
  const launches = [
    call("exec_command", {
      arguments: { cmd: "make all" },
      result: "Process running with session ID 1\nOutput:\nFIRST",
    }),
    call("Bash", {
      kind: "command",
      arguments: { command: "make all", run_in_background: true },
      result: "Command running in background with ID: b1",
      // The launch itself succeeded; that says nothing about the command.
      exitCode: 0,
    }),
  ];
  const cases = [
    [{ backgroundEnd: "completed", backgroundExitCode: 0 }, msg("agent.tool.command.success"), false],
    [{ backgroundEnd: "failed", backgroundExitCode: 1 }, "Exit code 1", true],
    [{ backgroundEnd: "lost", backgroundReason: "app_closed" }, undefined, false],
    [{}, undefined, false],
  ] as const;
  for (const launch of launches) {
    for (const [end, status, failed] of cases) {
      const c = { ...launch, payload: { ...launch.payload, ...end, backgroundOutput: "NEWEST" } };
      const [listed] = listBackgroundShells([{ role: "assistant", content: "", toolCalls: [c] }]);
      const view = await mount(<ToolCallRow call={c} shell={listed} />);
      await click(view.container.querySelector("button"));
      const name = `${launch.tool} ${JSON.stringify(end)}`;
      const output = view.container.querySelector("[data-testid=tool-command-output]");
      assert.equal(output?.textContent, "NEWEST", name);
      assert.equal(/#7A1E13/.test(output?.className ?? ""), failed, `${name}: ${output?.outerHTML}`);
      assert.equal(view.container.querySelector("[data-testid=tool-command-status]")?.textContent, status, name);
      await view.unmount();
    }
  }

  // No output is known, so the failed row does not repeat that the command runs.
  const silent = { ...launches[1]!, payload: { ...launches[1]!.payload, backgroundEnd: "failed", backgroundExitCode: 1 } };
  const [listed] = listBackgroundShells([{ role: "assistant", content: "", toolCalls: [silent] }]);
  const view = await mount(<ToolCallRow call={silent} shell={listed} />);
  await click(view.container.querySelector("button"));
  assert.doesNotMatch(view.container.textContent ?? "", /running in background/);
  assert.match(view.container.textContent ?? "", /Exit code 1/);
  await view.unmount();
});

void test("a background subagent that can stop shows Stop in its open row", async () => {
  let stops = 0;
  const view = await mount(
    <ToolCallRow call={backgroundAgent({ backgroundEnd: undefined })} onStop={() => stops++} />,
  );
  await click(view.container.querySelector("button"));
  await click(view.container.querySelector("button[aria-label^='Stop']"));
  assert.equal(stops, 1);
  await view.unmount();
  const none = await open(backgroundAgent({ backgroundEnd: undefined }));
  assert.equal(none.container.querySelector("button[aria-label^='Stop']"), null);
  await none.unmount();
});

void test("a message shows its recipient, its text and the outcome", async () => {
  const view = await openWith(
    call("SendMessage", {
      kind: "other",
      arguments: { to: "a1b2c3", summary: "More work", message: "Check the lexer too." },
      result: '{"success": true, "message": "Message queued for delivery"}',
    }),
    [backgroundAgent()],
  );
  assert.equal(
    view.container.querySelector("[data-testid=tool-native-message]")?.textContent,
    "Check the lexer too.Message queued for delivery",
  );
  noJson(view.container.textContent ?? "");
  await view.unmount();
});

void test("an ended question shows its options, the picked one marked, and a typed answer", async () => {
  const view = await open(
    call("AskUserQuestion", {
      kind: "other",
      arguments: {
        questions: [
          {
            question: "Which database?",
            header: "Database",
            multiSelect: false,
            options: [
              { label: "Postgres", description: "The one we run" },
              { label: "SQLite", description: "One file" },
            ],
          },
          { question: "Which name?", header: "Name", multiSelect: false, options: [{ label: "core" }, { label: "base" }] },
        ],
      },
      result:
        'User has answered your questions: "Which database?"="Postgres", "Which name?"="kernel". You can now continue with the user\'s answers in mind.',
    }),
  );
  const card = view.container.querySelector("[data-testid=tool-native-questions]");
  const picked = [...(card?.querySelectorAll("li[data-picked]") ?? [])].map((li) => li.textContent);
  assert.deepEqual(picked, ["1PostgresThe one we run", "kernel"]);
  assert.match(card?.textContent ?? "", /Which database\?.*SQLite.*Which name\?.*core.*base.*kernel/);
  assert.doesNotMatch(view.container.textContent ?? "", /multiSelect|You can now continue/);
  await view.unmount();
});

void test("an unknown tool hides empty values, names its keys in words and shows long text as prose", async () => {
  const long = `First line.\n\n${"More words here. ".repeat(20)}`;
  const view = await open(
    call("frobnicate", {
      kind: "other",
      arguments: { ownerId: "u1", dry_run: false, retries: 0, notes: "", tags: [], extra: {}, body: long, cmd: "ls -la" },
      result: "done",
    }),
  );
  const labels = [...view.container.querySelectorAll("dt")].map((dt) => dt.textContent);
  assert.deepEqual(labels.slice(0, 3), ["Owner ID", "Dry run", "Retries"]);
  assert.equal(labels.length, 5, labels.join());
  const prose = [...view.container.querySelectorAll("p")].find((p) => p.textContent?.startsWith("First line."));
  assert.equal(prose?.getAttribute("dir"), "auto");
  assert.ok(!prose?.closest("pre"));
  await view.unmount();
});

void test("a long report folds behind Show more", async () => {
  const report = Array.from({ length: 40 }, (_, i) => `Line ${i + 1}`).join("\n");
  const view = await open(call("Task", { kind: "subagent", arguments: { prompt: "Go" }, result: report }));
  const more = [...view.container.querySelectorAll("button")].find((b) => b.textContent === "Show more");
  assert.equal(more?.getAttribute("aria-expanded"), "false");
  await click(more);
  assert.equal(more?.getAttribute("aria-expanded"), "true");
  assert.match(view.container.textContent ?? "", /Line 40/);
  await view.unmount();
});

void test("a failed question or wait shows its error once and no answer or report", async () => {
  const question = await open(
    call("ask_question", { kind: "other", arguments: { question: "Go on?", options: ["Yes", "No"] }, result: "Timed out" }, "error"),
  );
  const text = question.container.textContent ?? "";
  assert.match(text, /Go on\?.*Yes.*No.*No answer/);
  assert.equal(text.split("Timed out").length, 2);
  assert.equal(question.container.querySelector("li[data-picked]"), null);
  await question.unmount();
  const wait = await open(call("TaskOutput", { kind: "other", arguments: { task_id: "x9" }, result: "No task found" }, "error"));
  assert.equal((wait.container.textContent ?? "").split("No task found").length, 2);
  await wait.unmount();
});

void test("a tool search whose saved result lost its names does not claim no results", async () => {
  const view = await open(call("ToolSearch", { kind: "other", arguments: { query: "select:WebFetch" }, result: "" }));
  assert.match(view.container.textContent ?? "", /select:WebFetch/);
  assert.doesNotMatch(view.container.textContent ?? "", /No results/);
  await view.unmount();
});

void test("a wait on an unknown id shows its arguments while it runs, and its error when it failed", async () => {
  const args = { task_id: "b1", block: true };
  const running = await open(call("TaskOutput", { kind: "other", arguments: args }, "running"));
  assert.ok(!running.container.querySelector("[data-testid=tool-native-agents]"));
  assert.match(running.container.textContent ?? "", /b1/);
  assert.doesNotMatch(running.container.textContent ?? "", /did not reach/);
  await running.unmount();
  const failed = await open(call("TaskOutput", { kind: "other", arguments: args, result: "No task found" }, "error"));
  assert.match(failed.container.textContent ?? "", /b1.*No task found/);
  assert.doesNotMatch(failed.container.textContent ?? "", /did not reach/);
  await failed.unmount();
  const mixed = await openWith(
    call("wait_agent", { kind: "other", arguments: { ids: ["a1b2c3", "zz"] } }, "running"),
    [backgroundAgent()],
  );
  assert.match(mixed.container.textContent ?? "", /Audit the parserDoneThe parser drops the last line\..*zz/);
  assert.doesNotMatch(mixed.container.textContent ?? "", /did not reach/);
  await mixed.unmount();
});

void test("a JSON report, task or message shows as rows", async () => {
  const sub = await open(
    call("Agent", { kind: "subagent", arguments: { prompt: '{"aim": "rate"}' }, result: '{"score": 3, "why": "good"}' }),
  );
  assert.match(sub.container.textContent ?? "", /TaskAimrateResultScore3Whygood$/i);
  noJson(sub.container.textContent ?? "");
  await sub.unmount();
  const empty = await open(call("Agent", { kind: "subagent", arguments: { prompt: "Go" }, result: '{"issues": []}' }));
  assert.match(empty.container.textContent ?? "", /Result—$/);
  await empty.unmount();
  const message = await open(
    call("SendMessage", { kind: "other", arguments: { to: "a1", message: '{"a": 1, "b": [2]}' }, result: "ok" }),
  );
  noJson(message.container.textContent ?? "");
  await message.unmount();
});

void test("an ACP subagent shows its own answer, never its stop reason", async () => {
  const acp = (result: string, transcript: unknown[]) =>
    open(call("subagent", { kind: "subagent", arguments: { description: "Research" }, result, transcript }));
  const answer = [{ kind: "text", text: "The real answer.", tools: 0, at: 1, end: 2 }];
  for (const result of ["end_turn", "completed", ""]) {
    const told = await acp(result, answer);
    assert.match(told.container.textContent ?? "", /TaskResearchResultThe real answer\.$/);
    await told.unmount();
    const silent = await acp(result, []);
    assert.match(silent.container.textContent ?? "", /DoneTaskResearch$/);
    await silent.unmount();
  }
  const untold = await open(
    call("subagent", { kind: "subagent", arguments: {}, result: "", transcript: answer }),
  );
  assert.match(untold.container.textContent ?? "", /DoneResultThe real answer\.$/);
  await untold.unmount();
});

void test("a subagent call with no task keeps its state, steps and result", async () => {
  const mountAgent = async (c: AgentToolCall) => {
    const view = await mount(<ToolCallRow call={{ ...c, reason: "Agent 1" }} nested="Read a.ts" />);
    await click(view.container.querySelector("button"));
    return view;
  };
  const running = await mountAgent(call("agent", { kind: "subagent", arguments: {} }, "running"));
  assert.match(running.container.textContent ?? "", /WorkingStepsRead a\.tsResultNo result yet[^]?$/);
  await running.unmount();
  const failed = await mountAgent(call("agent", { kind: "subagent", arguments: {}, result: "timeout" }, "error"));
  assert.match(failed.container.textContent ?? "", /FailedStepsRead a\.ts.*timeout$/);
  await failed.unmount();
  const other = await open(call("agent", { kind: "subagent", arguments: { ticket: "T-1" }, result: "Fixed." }));
  assert.match(other.container.textContent ?? "", /T-1/, "arguments that name no task still show");
  await other.unmount();
});

void test("a report loses the host's trailer and nothing else", async () => {
  const usage = "<usage>subagent_tokens: 5\ntool_uses: 1\nduration_ms: 9</usage>";
  const id = "agentId: a123 (use SendMessage with to: 'a123' to continue this agent)";
  const shown = async (result: string) => {
    const view = await open(call("Agent", { kind: "subagent", arguments: { prompt: "Go" }, result }));
    const text = (view.container.textContent ?? "").split("Result")[1];
    await view.unmount();
    return text;
  };
  assert.equal(await shown(`All fixed.\n${id}\n${usage}`), "All fixed.");
  assert.equal(await shown(`All fixed.\n${id}\nworktreePath: /tmp/w\nworktreeBranch: wt-1\n${usage}`), "All fixed.");
  const own = "worktreePath: /tmp/w is stale.\nThe log says agentId: a1 was slow";
  assert.equal(await shown(own), own);
});

void test("a finished wait shows its raw result once, and says that it is lost only when it is empty", async () => {
  const shown = async (ids: string[], result: unknown, agents: AgentToolCall[] = []) => {
    const view = await openWith(call("wait_agent", { kind: "other", arguments: { ids }, result }), agents);
    const text = view.container.querySelector("[data-testid=tool-native-agents]")?.textContent ?? "";
    await view.unmount();
    noJson(text);
    return text;
  };
  const LOST = /did not reach this chat/;
  for (const empty of ["", {}, "[]"]) assert.match(await shown(["a1"], empty), LOST);
  const cases: Array<[string[], unknown, RegExp]> = [
    [["a1"], "<findings>Two bugs</findings>", /FindingsTwo bugs$/],
    [["a1"], { name: "Audit", status: "completed", result: "Done." }, /^NameAudit.*Done\..*a1$/],
    [["a1"], { title: "Audit", status: "done", summary: "ok", findings: ["x", "y"] }, /ok.*Findings.*x.*y/],
    [["a1"], [{ id: "T1", status: "completed", note: "n1" }, { id: "T2", status: "failed", note: "n2" }], /T1.*n1.*T2.*n2.*a1$/],
    [["a1", "a2"], { audit: "clean", tests: "2 failed" }, /^Auditclean.*2 failed.*a1.*a2$/],
    [["a1", "a2"], "Both are clean.", /^Both are clean\..*a1.*a2$/],
    [["a1"], { status: {}, timed_out: true }, /^Timed out.*a1$/],
    [["a1"], { message: "Wait timed out.", timed_out: true }, /Wait timed out\./],
    [["a1", "a2"], { status: { a1: { completed: "Fine." } } }, /a1DoneFine\..*a2$/],
    [["a1", "a2"], { status: { a1: "running" } }, /a1WorkingNo result yet.*a2$/],
    [["a1"], { id: "a1", status: "completed" }, /a1Done$/],
  ];
  for (const [ids, result, want] of cases) {
    const text = await shown(ids, result);
    assert.match(text, want);
    assert.doesNotMatch(text, LOST);
  }
  // The host's own fields never hide the report that the chat holds.
  const known = await shown(["a1b2c3"], { agent_id: "a1b2c3", status: "completed", turns: 4 }, [backgroundAgent()]);
  assert.match(known, /The parser drops the last line\.Turns4$/);
});

void test("a message result that is a list or has no message shows as rows", async () => {
  for (const result of ['[{"ok":true}]', [{ ok: true }], { ok: true }]) {
    const view = await open(call("SendMessage", { kind: "other", arguments: { to: "a1", message: "hi" }, result }));
    const text = view.container.querySelector("[data-testid=tool-native-message]")?.textContent ?? "";
    noJson(text);
    assert.match(text, /hi.*Ok/);
    await view.unmount();
  }
});

void test("only simple field names read as words", async () => {
  const kept = { "react-dom": "1", macOS: "2", iPhone: "3", tvOS: "4" };
  const view = await open(
    call("frobnicate", { kind: "other", arguments: { ownerName: "a", owner_name: "b", baseURL: "c", userID: "d", ...kept } }),
  );
  const labels = [...view.container.querySelectorAll("dt")].map((dt) => dt.textContent);
  assert.deepEqual(labels, ["Owner name", "Owner name", "Base URL", "User ID", ...Object.keys(kept)]);
  await view.unmount();
});

void test("links in tool cards and ui blocks open in the built-in browser when Settings says so", async () => {
  const { registerLinkOpener } = await import("@/shared/lib/in-app-links");
  const { DEFAULT_DEVICE_PREFS, setDevicePrefs } = await import("@/shared/lib/device-prefs");
  const { nativeToolCard } = await import("./NativeToolBody");
  const { LinkResultsCard } = await import("./ToolResultCards");
  const { UiBlock } = await import("@/shared/ui/agent/ui-block-view");
  const url = "https://example.com/docs";
  const call: AgentToolCall = {
    id: "links",
    tool: "web_search",
    reason: "",
    status: "done",
    startedAt: 0,
    endedAt: 1,
    payload: { arguments: {}, result: [{ title: "Docs", url }] },
  };
  const cards: Record<string, React.ReactNode> = {
    "web hit": nativeToolCard({
      status: "done",
      view: { type: "web", target: "docs", hits: [{ title: "Docs", url }], text: "" },
    }),
    "tool result": <LinkResultsCard call={call} />,
    "ui block": <UiBlock source={`<link href="${url}">Docs</link>`} open={false} />,
  };
  const opened: string[] = [];
  const unregister = registerLinkOpener((href) => opened.push(href) > 0);
  // jsdom logs an error when a link that nobody stops tries to load its page.
  const quiet = (e: Event) => e.preventDefault();
  window.addEventListener("click", quiet);
  try {
    for (const [name, card] of Object.entries(cards)) {
      const view = await mount(card);
      const link = () => view.container.querySelector<HTMLAnchorElement>(`a[href="${url}"]`);
      if (!link())
        await React.act(async () => view.container.querySelector<HTMLElement>("button")?.click());
      assert.ok(link(), `${name}: has a link`);
      opened.length = 0;
      setDevicePrefs({ linkTarget: "system" });
      await React.act(async () => link()!.click());
      assert.deepEqual(opened, [], `${name}: default`);
      setDevicePrefs({ linkTarget: "app" });
      await React.act(async () => link()!.click());
      assert.deepEqual(opened, [url], name);
      await view.unmount();
    }
  } finally {
    window.removeEventListener("click", quiet);
    setDevicePrefs(DEFAULT_DEVICE_PREFS);
    unregister();
  }
});

// Each detail shows once: the open part of a row never says again what its line shows in full.
const times = (view: { container: Element }, part: string) => (view.container.textContent ?? "").split(part).length - 1;
const line = (view: { container: Element }) => view.container.querySelector("button[aria-expanded]");
/** A row as a host names it: `reason` is the text of its line. */
const named = (tool: string, reason: string, payload: Record<string, unknown>, status: AgentToolCall["status"] = "done") => ({
  ...call(tool, payload, status),
  reason,
});

void test("a sent message names its recipient once and reads as a quiet block with a status line", async () => {
  const sent = (result: unknown, status: AgentToolCall["status"] = "done") =>
    openWith(
      call("SendMessage", { kind: "other", arguments: { to: "a1b2c3", message: "Check the lexer too." }, result }, status),
      [backgroundAgent()],
    );
  const view = await sent("Resuming agent…");
  assert.equal(times(view, "Audit the parser"), 1, view.container.textContent ?? "");
  const card = view.container.querySelector("[data-testid=tool-native-message]");
  assert.equal(card?.textContent, "Check the lexer too.Resuming agent…");
  assert.match(card?.lastElementChild?.className ?? "", /text-muted-foreground/);
  await view.unmount();

  // An outcome that only says that the message went out adds nothing.
  for (const result of ["ok", "Sent.", '{"success": true, "message": "Success"}']) {
    const bare = await sent(result);
    assert.equal(bare.container.querySelector("[data-testid=tool-native-message]")?.textContent, "Check the lexer too.");
    await bare.unmount();
  }
  // A failed send always says so.
  const refused = await sent('{"success": false, "message": "No such agent"}');
  const why = refused.container.querySelector("[data-testid=tool-native-message]")?.lastElementChild;
  assert.equal(why?.textContent, "No such agent");
  assert.match(why?.className ?? "", /status-failed/);
  await refused.unmount();
  const bare = await sent('{"success": false, "message": "ok"}');
  assert.match(bare.container.textContent ?? "", /too\.ok$/);
  await bare.unmount();
  const failed = await sent("Agent is gone", "error");
  assert.equal(times(failed, "Agent is gone"), 1);
  await failed.unmount();
});

void test("a message whose line shows something else still names its recipient", async () => {
  const view = await openWith(
    named("SendMessage", "More work", { kind: "other", arguments: { to: "a1b2c3", message: "Go on." }, result: "ok" }),
    [backgroundAgent()],
  );
  assert.equal(view.container.querySelector("[data-testid=tool-native-message]")?.textContent, "To Audit the parserGo on.");
  await view.unmount();
});

const question = (over: Record<string, unknown> = {}) => ({
  question: "Which database?",
  header: "Database",
  multiSelect: false,
  options: [{ label: "Postgres", description: "The one we run" }, { label: "SQLite" }, { label: "MySQL" }],
  ...over,
});
const asked = (questions: unknown[], result?: string, status: AgentToolCall["status"] = "done") =>
  call("AskUserQuestion", { kind: "other", arguments: { questions }, result }, status);
/** What a sighted reader sees: the text without the parts for screen readers only. */
const seen = (el: Element | null | undefined) => {
  const copy = el?.cloneNode(true) as Element | undefined;
  copy?.querySelectorAll(".sr-only").forEach((n) => n.remove());
  return copy?.textContent ?? "";
};
const questionsCard = (view: { container: Element }) => view.container.querySelector("[data-testid=tool-native-questions]");

void test("one question shows in the line only; each option keeps its number and the picked one adds a check", async () => {
  for (const dir of ["ltr", "rtl"]) {
    document.documentElement.dir = dir;
    const view = await open(asked([question()], 'User has answered your questions: "Which database?"="SQLite".'));
    assert.match(line(view)?.textContent ?? "", /Which database\?/);
    assert.equal(seen(questionsCard(view)), "1PostgresThe one we run2SQLite3MySQL");
    const rows = [...(questionsCard(view)?.querySelectorAll("li") ?? [])];
    assert.deepEqual(rows.map((li) => li.hasAttribute("data-picked")), [false, true, false]);
    assert.deepEqual(rows.map((li) => li.querySelectorAll("svg").length), [0, 1, 0]);
    const layout = (li: Element) => [...li.children].slice(0, 2).map((el) => el.tagName);
    assert.deepEqual(layout(rows[1]!), layout(rows[0]!));
    for (const li of rows) assert.equal(li.firstElementChild?.getAttribute("aria-hidden"), "true");
    // The frame differs from the fill of the picked row.
    assert.match(rows[1]!.firstElementChild?.className ?? "", /\bborder-primary-foreground\/60\b/);
    assert.doesNotMatch(rows[1]!.firstElementChild?.className ?? "", /\bon-primary\b/);
    const badge = (li: Element) => (li.firstElementChild?.className ?? "").match(/\b(size-\d|rounded-\w+|mt-px)\b/g);
    assert.deepEqual(badge(rows[1]!), badge(rows[0]!));
    // The check sits at the end of the row in both directions.
    assert.match(rows[1]!.lastElementChild?.getAttribute("class") ?? "", /\bms-auto\b/);
    await view.unmount();
  }
  document.documentElement.removeAttribute("dir");
});

void test("with several questions only the first, which the line shows, is left out", async () => {
  const view = await open(
    asked(
      [question(), question({ question: "Which name?", options: [{ label: "core" }, { label: "base" }] })],
      'User has answered your questions: "Which database?"="Postgres", "Which name?"="kernel".',
    ),
  );
  assert.equal(
    seen(questionsCard(view)),
    "1PostgresThe one we run2SQLite3MySQLWhich name?1core2basekernel",
  );
  assert.equal(questionsCard(view)?.querySelector("dt.sr-only")?.textContent, "Which database?");
  await view.unmount();
});

void test("a question that the line cannot hold shows in full when the row opens", async () => {
  const long = `Which database? ${"More context. ".repeat(40)}End.`;
  const lines = "Which database?\nThe old one stays.";
  for (const text of [long, lines]) {
    const view = await open(asked([question({ question: text })]));
    assert.ok(seen(questionsCard(view)).startsWith(text), seen(questionsCard(view)));
    await view.unmount();
  }
  // A shorter one is cut by the width only: the open line wraps, so its end can be read.
  const px = layout(300, 200);
  try {
    const wide = await mount(<ToolCallRow call={asked([question({ question: "Which database do we keep for the next release?" })])} />);
    assert.ok(!isWrapped(wide));
    await click(line(wide));
    assert.ok(isWrapped(wide));
    await wide.unmount();
  } finally {
    px.restore();
  }
});

void test("a multi-select, a typed answer, a skipped and a waiting question keep their details", async () => {
  const many = await open(asked([question({ multiSelect: true })], 'User has answered your questions: "Which database?"="Postgres, MySQL".'));
  assert.deepEqual(
    [...(questionsCard(many)?.querySelectorAll("li[data-picked]") ?? [])].map((li) => li.textContent),
    ["1PostgresThe one we run", "3MySQL"],
  );
  await many.unmount();
  const typed = await open(asked([question()], 'User has answered your questions: "Which database?"="DuckDB".'));
  assert.equal(seen(questionsCard(typed)), "1PostgresThe one we run2SQLite3MySQLDuckDB");
  await typed.unmount();
  const skipped = await open(asked([question()]));
  assert.match(seen(questionsCard(skipped)), /^1Postgres.*No answer$/);
  await skipped.unmount();
  const waiting = await open(asked([question()], undefined, "running"));
  assert.equal(seen(questionsCard(waiting)), "1PostgresThe one we run2SQLite3MySQL");
  await waiting.unmount();
  const freeText = await open(asked([question({ options: [] }), question({ question: "Which name?", options: [] })], undefined, "running"));
  assert.match(seen(questionsCard(freeText)), /Which name\?/);
  await freeText.unmount();
});

void test("a typed answer has the frame and the check of a picked option", async () => {
  const picked = async (questions: unknown[], answer: string) => {
    const view = await open(asked(questions, `Your questions have been answered: "Which database?"="${answer}". You can now continue with these answers in mind.`));
    const rows = [...(questionsCard(view)?.querySelectorAll("li[data-picked]") ?? [])];
    const found = rows.map((li) => ({ text: li.textContent, frame: li.className, check: li.lastElementChild?.tagName, parts: li.children.length }));
    await view.unmount();
    return found;
  };
  const [listed] = await picked([question()], "SQLite");
  const [typed, ...more] = await picked([question()], "DuckDB");
  // The empty badge keeps the text in line with the options' text.
  assert.deepEqual({ ...typed, text: "2SQLite" }, listed);
  assert.equal(typed?.text, "DuckDB");
  assert.equal(more.length, 0);
  const [free] = await picked([question({ options: [] })], "DuckDB");
  assert.deepEqual(free, { ...typed, parts: 2 });
  const both = await picked([question({ multiSelect: true })], "Postgres, DuckDB");
  assert.deepEqual(both.map((row) => row.text), ["1PostgresThe one we run", "DuckDB"]);
  assert.equal(both[0]?.frame, both[1]?.frame);
});

void test("a missing or declined answer has no picked row and shows no CLI text", async () => {
  const none = "The user did not answer the questions.";
  for (const options of [question().options, []]) {
    const view = await open(asked([question({ options })], none));
    const card = questionsCard(view);
    assert.equal(card?.querySelectorAll("[data-picked]").length, 0);
    assert.equal(card?.querySelectorAll("dd svg").length, 0);
    assert.ok(seen(card).endsWith("No answer"), seen(card));
    assert.ok(!seen(card).includes(none));
    assert.match(card?.querySelector("dd p")?.className ?? "", /text-muted-foreground/);
    await view.unmount();
  }
  const declined = await open(asked([question()], "User declined to answer questions"));
  assert.equal(questionsCard(declined)?.querySelectorAll("[data-picked]").length, 0);
  assert.match(seen(questionsCard(declined)), /^You declined to answer/);
  await declined.unmount();
  const same = await open(asked([question()], `Your questions have been answered: "Which database?"="${none}". You can now continue with these answers in mind.`));
  assert.equal(questionsCard(same)?.querySelector("li[data-picked]")?.textContent, none);
  await same.unmount();
});

void test("a path, query or address in the line does not show again in the details", async () => {
  const cases: Array<[AgentToolCall, string, RegExp]> = [
    // Claude Code
    [named("Read", "src/a.ts", { kind: "file_read", arguments: { file_path: "src/a.ts" }, result: "x = 1" }), "src/a.ts", /x = 1/],
    [named("Write", "src/a.ts", { kind: "file_change", arguments: { file_path: "src/a.ts", content: "x = 1" }, result: "ok" }), "src/a.ts", /x = 1/],
    [named("Edit", "src/a.ts", { kind: "file_change", arguments: { file_path: "src/a.ts", old_string: "p", new_string: "q" } }), "src/a.ts", /-p\+q/],
    [named("Grep", "TODO", { kind: "file_read", arguments: { pattern: "TODO", path: "lib" }, result: "lib/b.ts" }), "TODO", /TODOliblib\/b\.ts/],
    [named("WebFetch", "https://x.test/a", { kind: "web_search", arguments: { url: "https://x.test/a", prompt: "Sum" }, result: "Fine." }), "https://x.test/a", /Fine\./],
    [named("Skill", "layout", { kind: "other", arguments: { skill: "layout", args: "wide" }, result: "Loaded" }), "layout", /wide.*Loaded/],
    // Codex: the line holds a verb and the path; an MCP line holds the server and the tool
    [named("fileChange", "Edit src/a.ts", { kind: "file_change", changes: [{ path: "src/a.ts", change: "modify", diff: "@@ -1 +1 @@\n-p\n+q\n" }] }), "src/a.ts", /-p\+q/],
    [named("fileChange", "Edit src/a.ts", { kind: "file_change", changes: [{ path: "src/a.ts", change: "add", diff: "@@ -0,0 +1 @@\n+q\n" }] }), "src/a.ts", /Added.*\+q/],
    [named("mcp__github__create_issue", "github: create_issue", { kind: "mcp_tool", arguments: { title: "Bug" }, result: "ok" }), "create_issue", /Bug.*ok/],
    // ACP hosts and fx: the title is the line
    [named("search", "TODO", { kind: "search", arguments: { query: "TODO" }, result: "lib/b.ts" }), "TODO", /lib\/b\.ts/],
    [named("subagent", "Find the bug", { kind: "subagent", arguments: { description: "Find the bug" }, result: "In a.ts" }), "Find the bug", /DoneResultIn a\.ts$/],
  ];
  for (const [c, text, rest] of cases) {
    const view = await open(c);
    assert.equal(times(view, text), 1, `${c.tool}: ${view.container.textContent}`);
    assert.match(view.container.textContent ?? "", rest);
    await view.unmount();
  }
});

void test("details that differ from the line stay whole", async () => {
  const several = await open(
    named("fileChange", "Edit a.ts, b.ts", {
      kind: "file_change",
      changes: [{ path: "a.ts", change: "modify", diff: "+p" }, { path: "b.ts", change: "modify", diff: "+q" }],
    }),
  );
  assert.match(several.container.textContent ?? "", /Changeda\.ts\+pChangedb\.ts\+q$/);
  await several.unmount();
  const moved = await open(
    named("fileChange", "Edit b.ts", { kind: "file_change", changes: [{ path: "b.ts", change: "move", diff: "", oldPath: "a.ts" }] }),
  );
  assert.match(moved.container.textContent ?? "", /Moveda\.ts → b\.ts$/);
  await moved.unmount();
  const cut = "x".repeat(400);
  const long = await open(named("subagent", cut, { kind: "subagent", arguments: { prompt: `${cut}END` }, result: "ok" }));
  assert.match(long.container.textContent ?? "", /xEND/);
  await long.unmount();
  const task = await open(named("Agent", "Find the bug", { kind: "subagent", arguments: { description: "Find the bug", prompt: "Look in src" }, result: "ok" }));
  assert.match(task.container.textContent ?? "", /DoneTaskLook in srcResult/);
  await task.unmount();
});

void test("a command shows once; a described command still shows in the details", async () => {
  const run = (reason: string, over: Record<string, unknown> = {}, status: AgentToolCall["status"] = "done") =>
    named("Bash", reason, { kind: "command", arguments: { command: "npm test" }, result: "all green", exitCode: 0, ...over }, status);
  const same = await open(run("npm test"));
  assert.equal(times(same, "npm test"), 1, same.container.textContent ?? "");
  assert.match(same.container.textContent ?? "", /all green/);
  assert.ok(same.container.querySelector("button[aria-label='Copy command']"), "the command can still be copied");
  await same.unmount();
  const described = await open(run("Run the tests"));
  assert.match(described.container.textContent ?? "", /Run the tests.*\$ npm test.*all green/);
  await described.unmount();
  // The live box follows the same rule, also when the stream dropped.
  const half = { result: undefined, exitCode: undefined, liveOutput: "half" };
  const px = layout(100, 300);
  for (const status of ["running", "error"] as const) {
    const live = await mount(<ToolCallRow call={run("npm test", half, status)} />);
    assert.equal(times(live, "npm test"), 1, live.container.textContent ?? "");
    assert.match(live.container.querySelector("[data-testid=tool-command]")?.textContent ?? "", /half/);
    assert.ok(live.container.querySelector("button[aria-label='Copy command']"));
    await live.unmount();
  }
  px.restore();
  const long = `echo ${"y".repeat(300)}`;
  for (const [reason, command] of [["Run the tests", "npm test"], [long, long], ["a\nb", "a\nb"]]) {
    const live = await mount(<ToolCallRow call={run(reason!, { ...half, arguments: { command } }, "running")} />);
    assert.ok(live.container.querySelector("[data-testid=tool-command]")?.textContent?.includes(`$ ${command}`), reason);
    await live.unmount();
  }
});

void test("a command that asks for more than the sandbox gives says so, also when its line shows the command", async () => {
  const access = (over: Record<string, unknown>) =>
    named("exec_command", "npm test", { arguments: { cmd: "npm test", ...over } }, "running");
  for (const [over, text] of [
    [{ unsandboxed: true }, msg("agent.tool.command.unsandboxed")],
    [{ allowed_domains: ["github.com"] }, "github.com"],
  ] as const) {
    const view = await open(access(over));
    assert.ok(view.container.querySelector("[data-testid=command-access]")?.textContent?.includes(text), text);
    assert.equal(times(view, "npm test"), 1, view.container.textContent ?? "");
    await view.unmount();
  }
  const plain = await mount(<ToolCallRow call={access({})} />);
  assert.equal(plain.container.querySelector("[data-testid=command-access]"), null);
  await plain.unmount();
});

void test("a running row that opens does not repeat its line", async () => {
  for (const [c, text] of [
    [named("web_search", "tokyo weather", { kind: "web_search", arguments: { query: "tokyo weather" } }, "running"), "tokyo weather"],
    [named("WebFetch", "https://a.dev/x", { kind: "web_fetch", arguments: { url: "https://a.dev/x", prompt: "Sum it up" } }, "running"), "https://a.dev/x"],
    [named("Read", "src/a.ts", { kind: "file_read", arguments: { file_path: "src/a.ts", limit: 5 } }, "running"), "src/a.ts"],
    [named("mcp__github__list", "github.list", { kind: "mcp_tool", arguments: { owner: "me" } }, "running"), "github.list"],
    [named("Agent", "Check the rows", { kind: "subagent", arguments: { description: "Check the rows", prompt: "Look" } }, "running"), "Check the rows"],
    [named("Agent", "Check the rows", { kind: "subagent", arguments: { prompt: "Check the rows" } }, "running"), "Check the rows"],
    [named("run_check", "lint", { arguments: { name: "lint" }, liveOutput: "checking" }, "running"), "lint"],
  ] as const) {
    const view = await mount(<ToolCallRow call={c} />);
    if (line(view)) await click(line(view));
    assert.equal(times(view, text), 1, `${c.tool}: ${view.container.textContent}`);
    await view.unmount();
  }
});

/** Gives lines a width, which jsdom does not have: `text` px of text in a pane that `resize` changes. */
function layout(text: number, pane: number) {
  const observers = new Set<{ el: Element | null; run: () => void }>();
  const proto = dom.window.HTMLElement.prototype;
  let measured = 0;
  // An openable line also holds a chevron.
  const room = (el: Element) => pane - (el.closest("button") ? 20 : 0);
  Object.defineProperty(proto, "clientWidth", { configurable: true, get(this: Element) { return this.classList.contains("group") ? pane : Math.min(text, Math.max(0, room(this))); } });
  Object.defineProperty(proto, "scrollWidth", {
    configurable: true,
    get(this: Element) {
      measured += 1;
      return this.closest("[data-wrapped]") || !pane ? Math.min(text, Math.max(0, room(this))) : text;
    },
  });
  Object.assign(globalThis, {
    ResizeObserver: class {
      entry: { el: Element | null; run: () => void };
      constructor(run: () => void) { this.entry = { el: null, run }; }
      observe(el: Element) { this.entry.el = el; observers.add(this.entry); }
      disconnect() { observers.delete(this.entry); }
    },
  });
  return {
    measured: () => measured,
    resize: (next: number) =>
      React.act(async () => {
        pane = next;
        for (const { el, run } of [...observers]) if (el?.isConnected) run();
      }),
    restore: () => {
      Reflect.deleteProperty(proto, "clientWidth");
      Reflect.deleteProperty(proto, "scrollWidth");
      Reflect.deleteProperty(globalThis, "ResizeObserver");
    },
  };
}
const webQuery = (query: string) => named("web_search", query, { kind: "web_search", arguments: { query } });
const isWrapped = (view: { container: Element }) => view.container.querySelector("[data-wrapped] [title]") !== null;

void test("a row with nothing new opens only while the width cuts its line, and then wraps it", async () => {
  const query = "東京の天気";
  const px = layout(200, 300);
  try {
    const view = await mount(<ToolCallRow call={webQuery(query)} />);
    assert.ok(!line(view), "the line fits and nothing is new");
    await px.resize(150);
    assert.equal(line(view)?.getAttribute("aria-expanded"), "false");
    assert.ok(!isWrapped(view));
    await px.resize(300);
    assert.ok(!line(view), "a row that never opened also follows the width");
    await px.resize(150);
    await click(line(view));
    assert.equal(line(view)?.getAttribute("aria-expanded"), "true");
    assert.ok(isWrapped(view));
    assert.equal(times(view, query), 1);
    assert.ok(!line(view)?.nextElementSibling, "no empty box below the line");
    // The wrapped line overflows nothing, and the row stays open and wrapped.
    await px.resize(140);
    assert.equal(line(view)?.getAttribute("aria-expanded"), "true");
    assert.ok(isWrapped(view));
    await click(line(view));
    assert.ok(!isWrapped(view));
    // The chevron takes room, so the line fits again only at 220, and the row does not swing between the two.
    await px.resize(210);
    assert.ok(line(view));
    await px.resize(220);
    assert.ok(!line(view));
    await px.resize(210);
    assert.ok(!line(view));
    assert.ok(px.measured() < 20, `measured ${px.measured()} times`);
    await view.unmount();
  } finally {
    px.restore();
  }
});

void test("an open row wraps its text only while the closed line would cut it", async () => {
  const task = "Review the changed rows";
  const agent = named("Agent", task, { kind: "subagent", background: true, arguments: { description: task, prompt: "Look", model: "claude-opus-5-5" } });
  const px = layout(200, 300);
  try {
    const view = await mount(<ToolCallRow call={agent} />);
    const closed = line(view)!.innerHTML.replace(/<svg.*?<\/svg>/g, "");
    await click(line(view));
    assert.ok(!isWrapped(view), "a text that fits stays beside its label");
    assert.equal(line(view)!.innerHTML.replace(/<svg.*?<\/svg>/g, ""), closed);
    // The open row follows the pane both ways, and measuring leaves no trace on it.
    for (const [pane, cut] of [[150, true], [140, true], [300, false], [150, true]] as const) {
      await px.resize(pane);
      assert.equal(isWrapped(view), cut, `${pane} px`);
      assert.equal(line(view)?.getAttribute("aria-expanded"), "true");
      assert.ok(!line(view)?.getAttribute("style"));
    }
    // A hidden chat keeps the form it had.
    await px.resize(0);
    assert.ok(isWrapped(view));
    // The chevron stands outside the part that wraps.
    assert.ok(line(view)?.lastElementChild?.matches("svg"));
    assert.ok(line(view)?.querySelector("[data-line]")?.textContent?.includes(task));
    await view.unmount();
  } finally {
    px.restore();
  }
});

void test("a live box that starts in a hidden chat waits for the first real width", async () => {
  const live = () => <ToolCallRow call={named("Bash", "npm test", { kind: "command", arguments: { command: "npm test" }, liveOutput: "ok" }, "running")} />;
  for (const [pane, cut] of [[150, true], [300, false]] as const) {
    const px = layout(200, 0);
    try {
      const view = await mount(live());
      const box = () => view.container.querySelector("[data-testid=tool-command]")?.textContent ?? "";
      assert.match(box(), /\$ npm test/, "no width yet, so nothing is left out");
      await px.resize(pane);
      assert.equal(box().includes("$ npm test"), cut);
      await view.unmount();
    } finally {
      px.restore();
    }
  }
});

void test("a live box names a command that the width cuts, and a resize does not move its output", async () => {
  const run = (over: Record<string, unknown>, status: AgentToolCall["status"] = "running") => (
    <ToolCallRow call={named("Bash", "npm test", { kind: "command", arguments: { command: "npm test" }, ...over }, status)} />
  );
  const named$ = (container: Element) => (container.querySelector("[data-testid=tool-command]")?.textContent ?? "").includes("$ npm test");
  for (const [pane, other] of [[150, 300], [300, 150]] as const) {
    const px = layout(200, pane);
    const container = document.createElement("div");
    document.body.append(container);
    const root = createRoot(container);
    try {
      await React.act(async () => root.render(run({ liveOutput: "1" })));
      const cut = pane === 150;
      assert.equal(named$(container), cut);
      await px.resize(other);
      await React.act(async () => root.render(run({ liveOutput: "1\n2" })));
      assert.equal(named$(container), cut, "the box keeps its first form");
      await React.act(async () => root.render(run({ liveOutput: "1\n2" }, "error")));
      assert.equal(named$(container), cut, "also when the stream drops");
      await px.resize(150);
      // The open line shows the whole command, so the box leaves it out at any width, and still does after the end.
      await click(line({ container }));
      assert.ok(!named$(container));
      await px.resize(300);
      assert.ok(!named$(container));
      await px.resize(150);
      await React.act(async () => root.render(run({ result: "1\n2\n3", exitCode: 0 }, "done")));
      assert.ok(!named$(container));
      assert.equal(line({ container })?.getAttribute("aria-expanded"), "true");
    } finally {
      await React.act(async () => root.unmount());
      container.remove();
      px.restore();
    }
  }
});

void test("text over the line's limit or on several lines shows whole in the details, once", async () => {
  const noArgs = (reason: string) => named("frobnicate", reason, { kind: "other", arguments: {} });
  const fits = await mount(<ToolCallRow call={noArgs("y".repeat(300))} />);
  assert.ok(!line(fits));
  await fits.unmount();
  for (const text of ["y".repeat(301), "first line\nsecond line"]) {
    const view = await open(noArgs(text));
    assert.equal(line(view)?.nextElementSibling?.textContent, text);
    assert.match(view.container.querySelector(".whitespace-pre-wrap")?.className ?? "", /\bwrap-anywhere\b/);
    await view.unmount();
  }
  // A description next to its command, a task next to its prompt.
  const long = "z".repeat(380);
  const described = await open(named("Bash", long, { kind: "command", arguments: { command: "make", description: long }, result: "ok", exitCode: 0 }));
  assert.match(line(described)?.nextElementSibling?.textContent ?? "", /^z{380}(?!z).*\$ make.*ok/);
  await described.unmount();
  const task = await open(named("Agent", long, { kind: "subagent", arguments: { description: long, prompt: "Look" }, result: "ok" }));
  assert.match(line(task)?.nextElementSibling?.textContent ?? "", /^z{380}.*Look/);
  await task.unmount();
  // Details that hold the text do not get it a second time.
  const cut = "w".repeat(400);
  for (const c of [
    named("Bash", cut, { kind: "command", arguments: { command: `${cut}END` }, result: "ok", exitCode: 0 }),
    named("Agent", cut, { kind: "subagent", arguments: { prompt: `${cut}END` }, result: "ok" }),
    named("WebSearch", cut, { kind: "web_search", arguments: { query: `${cut}END` }, result: "ok" }),
    named("frobnicate", cut, { kind: "other", arguments: { query: `${cut}END` }, result: "ok" }),
    named("fileChange", `Edit ${cut}`, { kind: "file_change", changes: [{ path: cut, change: "modify", diff: "+q" }] }),
  ]) {
    const view = await open(c);
    assert.equal(times({ container: line(view)!.nextElementSibling! }, cut), 1, c.tool);
    await view.unmount();
  }
});

void test("an argument that only has the same value as the line stays", async () => {
  const keys = async (reason: string, args: Record<string, unknown>) => {
    const view = await open(named("mcp__git__diff", reason, { kind: "mcp_tool", arguments: args }));
    const labels = [...view.container.querySelectorAll("dt")].map((dt) => dt.textContent);
    await view.unmount();
    return labels;
  };
  assert.deepEqual(await keys("main", { base: "main", head: "main" }), ["Base", "Head"]);
  assert.deepEqual(await keys("src/a.ts", { path: "src/a.ts", mode: "x", new_path: "src/a.ts" }), ["Mode", "New path"]);
});

void test("a row with nothing new does not open", async () => {
  const send = (reason: string, args: Record<string, unknown>, result: string) =>
    named("SendMessage", reason, { kind: "other", arguments: args, result });
  for (const c of [
    send("Please check it", { message: "Please check it" }, "ok"),
    send("Please check it", { message: "Please check it" }, "Please check it"),
    named("fileChange", "Edit src/a.ts", { kind: "file_change", changes: [{ path: "src/a.ts", change: "modify", diff: "" }] }),
    named("mcp__github__list", "github.list", { kind: "mcp_tool", arguments: {} }, "running"),
    named("Bash", "true", { kind: "command", arguments: { command: "true" }, result: "" }),
  ]) {
    const view = await mount(<ToolCallRow call={c} />);
    if (c.tool === "mcp__github__list") {
      await click(line(view));
      assert.ok(!view.container.querySelector("[data-testid=tool-native-mcp]"));
    } else assert.ok(!line(view), `${c.tool}: ${view.container.textContent}`);
    await view.unmount();
  }
  // A message that is only equal to its recipient's name is news.
  const same = await open(send("", { to: "Ada", message: "Ada" }, "ok"));
  assert.equal(same.container.querySelector("[data-testid=tool-native-message]")?.textContent, "Ada");
  await same.unmount();
  // A failure with no output still tells its exit code.
  const failed = await open(named("Bash", "false", { kind: "command", arguments: { command: "false" }, exitCode: 3 }, "error"));
  assert.match(line(failed)?.nextElementSibling?.textContent ?? "", /3/);
  await failed.unmount();
});

void test("an open row that loses its details goes back to a plain line", async () => {
  const run = (over: Record<string, unknown>) => (
    <ToolCallRow call={named("Bash", "make", { kind: "command", arguments: { command: "make" }, ...over }, "running")} />
  );
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => root.render(run({ exitCode: 1 })));
  await click(line({ container }));
  assert.equal(line({ container })?.getAttribute("aria-expanded"), "true");
  await React.act(async () => root.render(run({ liveOutput: "half" })));
  // The live box below has its own button, so look at the row's line only.
  assert.ok(!container.querySelector("[title]")?.closest("button"), "the row does not open");
  assert.ok(!isWrapped({ container }));
  await React.act(async () => root.unmount());
});

void test("a wait on a named agent keeps its other fields, its note and its lost report", async () => {
  const cases: Array<[unknown, RegExp]> = [
    [{ name: "Audit", turns: 4 }, /Turns4$/],
    [{ agents: [{ name: "Audit" }], hint: "Ask again" }, /Ask again/],
    [{ name: "Audit" }, /did not reach this chat/],
  ];
  for (const [result, want] of cases) {
    const view = await open(named("wait_agent", "Audit", { kind: "other", arguments: {}, result }));
    assert.match(view.container.querySelector("[data-testid=tool-native-agents]")?.textContent ?? "", want);
    await view.unmount();
  }
});

void test("a wait on one agent that the line names shows its state and report only", async () => {
  const wait = (ids: string[]) => call("wait_agent", { kind: "other", arguments: { ids }, result: "" });
  const one = await openWith(wait(["a1b2c3"]), [backgroundAgent()]);
  assert.equal(times(one, "Audit the parser"), 1);
  assert.equal(
    one.container.querySelector("[data-testid=tool-native-agents]")?.textContent,
    "DoneThe parser drops the last line.",
  );
  await one.unmount();
  const two = await openWith(wait(["a1b2c3", "zz"]), [backgroundAgent()]);
  assert.match(two.container.querySelector("[data-testid=tool-native-agents]")?.textContent ?? "", /^Audit the parserDone/);
  await two.unmount();
});

void test("a call shows the picture that the engine has for its MCP server, asked for once", async () => {
  const picture = "data:image/png;base64,AAAA";
  const asked: string[] = [];
  const before = globalThis.fetch;
  Object.assign(dom.window, { __APP_ENV__: { apiUrl: "http://api.test", appVersion: "0", localMode: true } });
  globalThis.fetch = async (input) => {
    asked.push(String(input instanceof Request ? input.url : input));
    return Response.json({ result: { Axiom: picture } });
  };
  try {
    const rows = await mount(
      <>
        <ToolCallRow call={call("mcp__axiom__query", { kind: "mcp_tool", arguments: {} })} />
        <ToolCallRow call={call("axiom.query", { kind: "mcp_tool", arguments: {} })} />
        <ToolCallRow call={call("mcp__other__query", { kind: "mcp_tool", arguments: {} })} />
        <ToolCallRow call={call("Read", { kind: "file_read", arguments: { file_path: "a.ts" } })} />
      </>,
    );
    await React.act(async () => new Promise((done) => setTimeout(done, 20)));
    assert.deepEqual(
      [...rows.container.children].map((row) => row.querySelector("img")?.getAttribute("src") ?? null),
      [picture, picture, null, null],
    );
    assert.deepEqual(asked.filter((url) => url.includes("engine")), ["http://api.test/local/engine/v1/mcp/serverIcons"]);
    await rows.unmount();
  } finally {
    globalThis.fetch = before;
    delete dom.window.__APP_ENV__;
  }
});
