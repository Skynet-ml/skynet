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
const { EntryRow } = await import("./EntryRow");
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
  assert.equal(text, "Audit the parserDoneThe parser drops the last line.");
  assert.doesNotMatch(view.container.textContent ?? "", /50000|retrieval/i);
  await view.unmount();

  const skynet = await openWith(
    call("wait_agent", { kind: "other", arguments: { timeout_seconds: 50 }, result: "" }),
    [backgroundAgent()],
  );
  assert.match(skynet.container.textContent ?? "", /Audit the parserDoneThe parser drops the last line\.$/);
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
    "To Audit the parserCheck the lexer too.Message queued for delivery",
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
  assert.equal(picked.length, 1);
  assert.match(picked[0] ?? "", /^Postgres/);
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
  const { NativeToolBody } = await import("./NativeToolBody");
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
    "web hit": (
      <NativeToolBody
        status="done"
        view={{ type: "web", target: "docs", hits: [{ title: "Docs", url }], text: "" }}
      />
    ),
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
