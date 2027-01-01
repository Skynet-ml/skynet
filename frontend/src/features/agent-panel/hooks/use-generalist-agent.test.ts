import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { mock, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import ts from "typescript";

import {
  useFollowStartSteps,
  useOneReadAtATime,
  useReloadOnServerTurn,
  useResyncOnTurnEnd,
} from "./use-seen-on-leave.ts";

const stubs: Record<string, string> = {
  "./engine-media": "export const engineMedia = async () => new Map();",
  "../lib/engine-tool-cards":
    "export const isToolCard = (id) => globalThis.toolCards?.has(id) ?? false;" +
    "export const followToolCards = (chat, handlers) => { (globalThis.toolStreams ??= new Map()).set(chat, handlers);" +
    " return () => globalThis.toolStreams.delete(chat); };",
  "../lib/engine-turns":
    "export const engineSteerChannel = (_key, other) => other;" +
    "export const onEngine = () => globalThis.engineChats === true; export const isEngineTurn = () => globalThis.engineChats === true;",
  "./use-worktree-setup":
    "export const settledWorkspace = async (workspace) => (globalThis.settleWorkspace ? globalThis.settleWorkspace(workspace) : workspace);",
  "react-toastify": "export const toast = { info() {}, error(m) { (globalThis.toastErrors ??= []).push(m); } };",
  "@/features/local-runtime":
    "export const localAgentEffort = () => null;" +
    "export class ModelNotSentError extends Error {}" +
    "export const localAgentModel = async (...args) => { (globalThis.modelAsks ??= []).push(args);" +
    " args[3]?.listed?.(globalThis.turnLists ?? null);" +
    " return globalThis.modelAnswer ? globalThis.modelAnswer() : globalThis.cliModel ?? null; };" +
    "export const localModelRefusalMessage = () => null;" +
    "export const noteTurnRefusal = (...args) => { (globalThis.turnRefusals ??= []).push(args); };" +
    "export const pickedCliAccount = (picks, model) => picks[model?.split('/')[0]];" +
    "export const useLocalStatus = () => ({});" +
    "export const hostCliCapabilities = () => globalThis.cliCaps ?? null;" +
    "export const hostCliChatModes = () => ['supervised', 'auto_accept_edits', 'auto', 'full_access'];" +
    "export const isHostCliModelId = (model) => !!model?.includes('/');" +
    "export const hostCliTurnModel = (pick) => pick ?? globalThis.cliTurnModel ?? null;",
  "@/features/settings":
    "export const composerSeed = () => ({ model: null, effort: null });" +
    "export const readPref = (key) => (key === 'agentCodeMode' && globalThis.codeMode === true) || (key === 'agentCommandSandbox' && globalThis.commandSandbox === true);" +
    "export const rememberComposerPick = () => {};",
  "@/shared/lib/messages": "export const msg = (k) => k; export const formatMsg = (k) => k;",
  "@/shared/lib/i18n": "export const I18N_KEY = { BILLING_INSUFFICIENT_FUNDS: 'funds'," +
    " AGENT_CLI_ACCOUNT_SIGNED_OUT: 'agent.cli.account_signed_out'," +
    " AGENT_CLI_NO_PLAN_MODE: 'agent.cli.no_plan_mode' }; export const tI18n = (k) => k;",
  "@/shared/lib/user-error":
    "export const knownErrorCodeMessage = (c, p) => (c === 'agent.cli.updating' ? `${c}:${p?.cli}` :" +
    " c === 'agent.cli.account_signed_out' ? `${c}:${p?.name}` : undefined);",
  "@/shared/lib/runtime-locale": "export const getActiveLocale = () => 'en';",
  "@/shared/lib/model-catalog": "export const isSavedKeyPick = (pick) => !!pick && pick.includes('::');",
  "@/shared/lib/paired-may": "export const pairedMay = () => true;",
  "@/shared/lib/runtime-env": "export const isLocalMode = () => globalThis.hostedWeb !== true; export const getRuntimeEnv = () => ({ apiUrl: '' });",
  "@/shared/lib/api":
    "export const webPicked = () => globalThis.onWeb === true; export const hostedRunsAvailable = () => false;" +
    "export const apiUrl = (p) => p; export const fetchWithAuthRetry = async () => Response.json(globalThis.storedChat);" +
    "export const postAgentSteer = async (...args) => { (globalThis.steers ??= []).push(args); return null; };" +
    "export const withdrawAgentSteers = async () => null;",
  "../lib/stream":
    "export const streamGeneralistAgent = (req, handlers) => new Promise((resolve) =>" +
    " globalThis.agentTestCalls.push({ req, handlers, close: resolve }));" +
    "export const streamCompaction = async () => {};" +
    "export const confirmGeneralistApproval = async (...args) => {" +
    " (globalThis.approvalCalls ??= []).push(args); await globalThis.approvalGate;" +
    " return globalThis.approvalOk ?? true; };" +
    "export const submitUserInput = async (...args) => {" +
    " (globalThis.inputCalls ??= []).push(args);" +
    " await globalThis.inputGate; return globalThis.inputOutcome ?? 'sent'; };" +
    "export const stopCliSubagent = async (id, _source, chat) => {" +
    " if (chat) (globalThis.backgroundStops ??= []).push([id, chat]);" +
    " (globalThis.subagentStops ??= []).push(id); await globalThis.subagentGate;" +
    " return globalThis.subagentStopOutcome ?? 'cancelled'; };" +
    "export const stopTurn = async (...args) => {" +
    " (globalThis.turnStops ??= []).push(args); await globalThis.turnStopGate; };" +
    "export const prewarmHostCli = async (body) => { (globalThis.prewarmed ??= []).push(body); };",
  "../lib/conversation-api":
    "export const loadConversation = async () => { await globalThis.loadGate;" +
    " return { detail: globalThis.savedDetail ?? null, missing: globalThis.savedMissing === true }; };",
  "../lib/chat-media": "export const deleteChatMedia = async () => {}; export const knownMedia = (id) => ({ id, name: `${id}.txt`, kind: 'document' });",
};
const src = new URL("../../../", import.meta.url);
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (stubs[specifier]) {
      return { shortCircuit: true, url: `data:text/javascript,${encodeURIComponent(stubs[specifier])}` };
    }
    // The hook takes only these helpers from the tab, which node cannot load as a .tsx file.
    if (specifier === "@/features/artifacts/tabs/subagents-tab") {
      return { shortCircuit: true, url: new URL("features/artifacts/lib/background-tasks.ts", src).href };
    }
    const base = specifier.startsWith("@/")
      ? new URL(specifier.slice(2), src)
      : specifier.startsWith(".") && !/\.tsx?$/.test(specifier) && context.parentURL?.startsWith("file:")
        ? new URL(specifier, context.parentURL)
        : null;
    if (base) {
      for (const ext of [".ts", ".tsx", "/index.ts"]) {
        const url = new URL(base.href + ext);
        if (existsSync(url)) return { shortCircuit: true, url: url.href };
      }
    }
    return nextResolve(specifier, context);
  },
  // node strips types only, so the banner and its buttons need their JSX compiled.
  load(url, context, nextLoad) {
    if (!url.endsWith(".tsx") || url.includes("/node_modules/")) return nextLoad(url, context);
    const { outputText } = ts.transpileModule(readFileSync(new URL(url), "utf8"), {
      compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext, jsx: ts.JsxEmit.ReactJSX },
    });
    return { format: "module", source: outputText, shortCircuit: true };
  },
});

const { LIVE_OUTPUT_MAX_CHARS, cliTurnOptions, tailOutput, useGeneralistAgent } = await import(
  "./use-generalist-agent.ts"
);
const { BACKGROUND_WAKE, SCREEN_KICKOFF, hideKickoffs } = await import("../lib/screen-agent.ts");
const { listTurn, planState } = await import("../lib/todo-view.ts");
const { getConversation } = await import("../lib/conversation-api.ts");
const { withLatePicks } = await import("../lib/user-input.ts");
const { partsFromWire } = await import("../../../shared/ui/agent/model-parts.ts");
const { show, written } = await import("../../../shared/ui/agent/__fixtures__/written.ts");
const { createRoot } = await import("react-dom/client");

interface Call {
  req: Record<string, unknown>;
  handlers: Record<string, (...args: unknown[]) => void> & { signal: AbortSignal };
  close: () => void;
}
type Agent = ReturnType<typeof useGeneralistAgent>;
type SavedMessages = import("./use-generalist-agent.ts").SavedMessages;

/** Render the hook; ``titles`` records each ``onConversationTitle`` call. */
async function mount(
  wizardState: Record<string, unknown> = {},
  environmentId: string | null = null,
  workspace: import("../lib/chat-workspace.ts").ChatWorkspace | null = null,
  rollsBack?: { current: boolean | undefined },
) {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  const calls: Call[] = [];
  Object.assign(globalThis, { agentTestCalls: calls });
  const titles: unknown[][] = [];
  const missed: unknown[][] = [];
  const afterWake: string[] = [];
  const turnEnds: [turn: number, code: string | null][] = [];
  const toolEnds: unknown[][] = [];
  const turnStarts: unknown[][] = [];
  const agent: { current: Agent | null } = { current: null };
  function Probe() {
    agent.current = useGeneralistAgent({
      wizardState: wizardState as never,
      trustMode: "supervised",
      environmentId,
      workspace,
      rollsBack,
      onConversationTitle: (...args) => titles.push(args),
      onConversationTitleMissed: (...args) => missed.push(args),
      onAfterWake: (id) => afterWake.push(id),
      onToolEnd: (ev, ctx) => toolEnds.push([ev.id, ev.tool, ev.result, ctx.isActive]),
      onTurnStart: (...args) => {
        const turn = turnStarts.push(args);
        return (code) => turnEnds.push([turn, code]);
      },
    });
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  await React.act(async () => root.render(React.createElement(Probe)));
  const act = (fn: () => void) => React.act(async () => fn());
  return { agent: () => agent.current!, calls, titles, missed, afterWake, toolEnds, turnStarts, turnEnds, act, unmount: () => React.act(async () => root.unmount()) };
}

const done = { assistant_message: "hi", model: null, served_model: null, stats: null };

test("a turn whose model is not known starts nothing, and keeps its message with a retry", async () => {
  const { agent, calls, act, unmount } = await mount();
  const globals = globalThis as { modelAnswer?: () => Promise<string>; modelAsks?: unknown[][] };
  try {
    await act(() => agent().setCliAccount("codex-cli", "work"));
    await act(() => agent().setModel("codex-cli/a"));
    let refuse: (error: Error) => void = () => {};
    globals.modelAnswer = () => new Promise((_resolve, reject) => (refuse = reject));
    globals.modelAsks = [];
    await act(() => agent().send("go"));
    // The turn asks for the models of its own chat and account.
    const [model, hosted, web, { listed: _, ...of }] = globals.modelAsks.at(-1) as [string, boolean, boolean, object & { listed: unknown }];
    assert.deepEqual([model, hosted, web, of], ["codex-cli/a", false, false, { chat: null, picks: { "codex-cli": "work" }, folder: null }]);
    await act(() => refuse(new Error("this account does not have it")));
    assert.equal(calls.length, 0);
    assert.equal(agent().error, "this account does not have it");
    assert.equal(agent().status, "error");
    assert.equal(agent().messages[0]!.content, "go");

    // A pick that changes while the list loads belongs to the next message.
    let resolve: (model: string) => void = () => {};
    globals.modelAnswer = () => new Promise((done) => (resolve = done));
    await act(() => agent().retry());
    await act(() => agent().setCliAccount("codex-cli", "first"));
    await act(() => resolve("codex-cli/a"));
    assert.equal(calls.length, 1);
    assert.equal(calls[0]!.req.model, "codex-cli/a");
    assert.equal(calls[0]!.req.cli_account, "work");
  } finally {
    delete globals.modelAnswer;
    await unmount();
  }
});

test("the first message of a chat waits for its worktree choice, and an unknown choice sends nothing", async () => {
  const folder = { provider: "local" as const, repository: null, path: "/p/app" };
  const { agent, calls, act, unmount } = await mount({}, null, folder);
  const globals = globalThis as { settleWorkspace?: (workspace: object) => Promise<object>; modelAsks?: unknown[][] };
  try {
    globals.settleWorkspace = async () => {
      throw new Error("no settings");
    };
    globals.modelAsks = [];
    await act(() => agent().send("go"));
    // A CLI can have models of its own for the chat's folder.
    assert.equal((globals.modelAsks.at(-1)![3] as { folder: string }).folder, "/p/app");
    assert.equal(calls.length, 0);
    assert.equal(agent().error, "no settings");
    assert.equal(agent().messages[0]!.content, "go");

    let settle: () => void = () => {};
    globals.settleWorkspace = (workspace) =>
      new Promise((resolve) => (settle = () => resolve({ ...workspace, envMode: "worktree" })));
    await act(() => agent().retry());
    assert.equal(calls.length, 0);
    await act(() => settle());
    assert.equal((calls[0]!.req.workspace as { env_mode: string }).env_mode, "worktree");
  } finally {
    delete globals.settleWorkspace;
    await unmount();
  }
});

test("a turn that the user stops while its model is not known shows no refusal and starts nothing", async () => {
  const { agent, calls, act, unmount } = await mount();
  const globals = globalThis as { modelAnswer?: () => Promise<string> };
  try {
    for (const end of ["refused", "known"]) {
      let settle = () => {};
      globals.modelAnswer = () =>
        new Promise((resolve, reject) => {
          settle = () => (end === "known" ? resolve("codex-cli/a") : reject(new Error("no models")));
        });
      await act(() => agent().send("go"));
      await act(() => agent().stop());
      await act(() => settle());
      assert.equal(agent().error, null);
      assert.notEqual(agent().status, "error");
      // The request of a stopped turn has an aborted signal, so it does not go out.
      assert.ok(calls.every((call) => call.handlers.signal!.aborted));
    }
  } finally {
    delete globals.modelAnswer;
    await unmount();
  }
});

test("each turn reports its own end once, also while another chat shows", async () => {
  const { agent, calls, turnStarts, turnEnds, act, unmount } = await mount();
  try {
    await act(() => agent().setModel("acme::c"));
    await act(() => agent().send("first chat"));
    assert.deepEqual(turnStarts, [["local", "acme::c"]]);
    await act(() => agent().newSession());
    await act(() => agent().send("second chat"));
    await act(() => calls[0]!.handlers.onError!("used up", "provider_quota"));
    assert.deepEqual(turnEnds, [[1, "provider_quota"]]);
    await act(() => calls[1]!.handlers.onDone!(done));
    await act(() => calls[1]!.handlers.onError!("late", "provider_quota"));
    assert.deepEqual(turnEnds.splice(0), [[1, "provider_quota"], [2, null]]);
    // An error with no code is not a good end, and a stopped turn proves nothing.
    await act(() => agent().send("third"));
    await act(() => calls[2]!.handlers.onError!("broken"));
    await act(() => agent().send("fourth"));
    await act(() => agent().stop());
    await act(() => calls[3]!.handlers.onDone!(done));
    assert.deepEqual(turnEnds, [[3, ""]]);
  } finally {
    await unmount();
  }
});

test("a refusal shows the translation of its code, or the server's text", async () => {
  const { agent, calls, act, unmount } = await mount();
  try {
    for (const [args, shown] of [
      [["Codex is updating now.", "agent.cli.updating", { cli: "Codex" }], "agent.cli.updating:Codex"],
      // A refusal of the request itself has no params, so its template would show an empty placeholder.
      [["Codex is updating now.", "agent.cli.updating"], "Codex is updating now."],
      [["Something else.", "agent.cli.unknown", {}], "Something else."],
      [["No credit.", "funds", {}], "agent.error.insufficient_funds"],
      [["Signed out.", "agent.cli.account_signed_out", { name: "Work" }], "agent.cli.account_signed_out:Work"],
      // The first account has no name, so the CLI's own text stays.
      [["No login.", "agent.cli.account_signed_out", { provider: "codex-cli", account: "first" }], "No login."],
    ] as const) {
      await act(() => agent().send("go"));
      await act(() => calls.at(-1)!.handlers.onError!(...args));
      assert.equal(agent().error, shown);
    }
  } finally {
    await unmount();
  }
});

test("a failed turn hands its code and its own lists to the model list once, and a stopped turn never", async () => {
  const globals = globalThis as { turnLists?: object; turnRefusals?: unknown[][] };
  const { agent, calls, act, unmount } = await mount();
  const params = { provider: "codex-cli", account: "first" };
  try {
    const lists = (globals.turnLists = { accounts: "codex_account=first", at: 7 });
    globals.turnRefusals = [];
    await act(() => agent().send("go"));
    globals.turnLists = { accounts: "", at: 9 };
    await act(() => calls.at(-1)!.handlers.onError!("No login.", "agent.cli.account_signed_out", params));
    assert.deepEqual(globals.turnRefusals, [[lists, "agent.cli.account_signed_out", params]]);
    await act(() => agent().send("again"));
    await act(() => agent().stop());
    await act(() => calls.at(-1)!.handlers.onError!("No login.", "agent.cli.account_signed_out", params));
    assert.equal(globals.turnRefusals.length, 1);
  } finally {
    delete globals.turnLists;
    await unmount();
  }
});

test("an error after done leaves the next turn untouched", async () => {
  const { agent, calls, act, unmount } = await mount();
  try {
    await act(() => agent().send("one"));
    await act(() => {
      calls[0]!.handlers.onConversationMeta!({ conversation_id: "c1", title: "one" });
      calls[0]!.handlers.onDone!(done);
    });
    await act(() => agent().send("two"));
    await act(() => calls[1]!.handlers.onToolStart!({ id: "t1", tool: "list_jobs", arguments: {} }));

    await act(() => calls[0]!.handlers.onError!("socket closed"));
    assert.equal(agent().status, "streaming");
    assert.equal(agent().error, null);
    const last = agent().messages[agent().messages.length - 1];
    assert.equal(last?.toolCalls?.[0]?.status, "running");

    await act(() => agent().stop());
    assert.equal(calls[1]!.handlers.signal.aborted, true);
  } finally {
    await unmount();
  }
});

test("a turn asks for code mode only while the setting is on", async () => {
  const { agent, calls, act, unmount } = await mount();
  try {
    await act(() => agent().send("one"));
    assert.equal(calls[0]!.req.code_mode, undefined);
    // The Mac keeps the setting for scheduled turns, so "off" must differ from "not sent".
    assert.equal(calls[0]!.req.command_sandbox, false);
    await act(() => calls[0]!.handlers.onDone!(done));
    Object.assign(globalThis, { codeMode: true, commandSandbox: true });
    await act(() => agent().send("two"));
    assert.equal(calls[1]!.req.code_mode, true);
    assert.equal(calls[1]!.req.command_sandbox, true);
  } finally {
    Object.assign(globalThis, { codeMode: false, commandSandbox: false });
    await unmount();
  }
});

test("a prewarmed CLI gets code mode only while the setting is on, as its first turn does", async () => {
  const g = globalThis as { prewarmed?: Record<string, unknown>[] };
  Object.assign(globalThis, { cliCaps: new Set(["fork"]), cliModel: "cli" });
  try {
    for (const codeMode of [false, true]) {
      g.prewarmed = [];
      Object.assign(globalThis, { codeMode });
      const { act, unmount } = await mount();
      await act(() => {});
      await unmount();
      assert.deepEqual(g.prewarmed.map((body) => body.code_mode), [codeMode || undefined]);
    }
  } finally {
    Object.assign(globalThis, { codeMode: false, cliCaps: null, cliModel: null });
    delete g.prewarmed;
  }
});

test("a turn that only updates the to-do list says that no reply came, as its call is not drawn", async () => {
  const reply = async (tool: string) => {
    const { agent, calls, act, unmount } = await mount();
    try {
      await act(() => agent().send("go"));
      const h = calls[0]!.handlers;
      await act(() => h.onToolStart!({ id: "t1", tool, arguments: { todos: [] } }));
      await act(() => h.onToolEnd!({ id: "t1", tool, status: "ok", result: "ok" }));
      await act(() => h.onDone!({ ...done, assistant_message: "" }));
      const last = agent().messages[agent().messages.length - 1];
      assert.equal(last?.toolCalls?.length, 1, "the call stays in the message");
      return last?.content;
    } finally {
      await unmount();
    }
  };
  assert.equal(await reply("TodoWrite"), "auto.features.agent.panel.hooks.use.generalist.agent.literal.5");
  assert.equal(await reply("Bash"), "");
});

for (const end of ["stop", "stop with a call", "error", "done"] as const) {
  test(`a to-do list is cut short only when its turn does not finish: ${end}`, async () => {
    const { agent, calls, act, unmount } = await mount();
    try {
      await act(() => agent().send("go"));
      const h = calls[0]!.handlers;
      await act(() => h.onConversationMeta!({ conversation_id: "c1", title: "go" }));
      if (end !== "stop") {
        await act(() => h.onToolStart!({ id: "t1", tool: "exec_command", arguments: {} }));
      }
      const steps = [{ step: "Read", status: "in_progress" }];
      await act(() => h.onTodoUpdate!({ explanation: "", steps }));
      if (end === "error") await act(() => h.onError!("socket closed"));
      else if (end === "done") await act(() => h.onDone!(done));
      else await act(() => agent().stop());
      const todos = agent().messages.at(-1)?.todos;
      assert.deepEqual(todos?.steps, steps);
      assert.equal(todos?.cutShort ?? false, end !== "done");
    } finally {
      await unmount();
    }
  });
}

type TodoSteps = NonNullable<Agent["messages"][number]["todos"]>["steps"];
type ChatStep =
  | ["send" | "hidden" | "steer" | "late steer", text: string]
  | ["edit", index: number, text: string]
  | ["list", TodoSteps]
  | ["task", id: string]
  | ["retry" | "done" | "stop" | "error"];

/** The rows that the server stores for the steps of a chat, as `_do_persist` and `_ended_todos` write them. */
function storedRows(chat: readonly ChatStep[]): Record<string, unknown>[] {
  let rows: Record<string, unknown>[] = [];
  let calls: Record<string, unknown>[] = [];
  let todos: { explanation: string; steps: TodoSteps; cut_short?: boolean } | null = null;
  // The parts of the running turn's reply, one more for each message that found some work.
  let parts: Record<string, unknown>[] = [];
  const closePart = () => {
    parts.push({ role: "assistant", content: "", tool_calls: calls, todos });
    rows.push(parts.at(-1)!);
    calls = [];
    todos = null;
  };
  const ask = (content: string, steer?: true) => rows.push({ role: "user", content, steer });
  for (const [kind, value, text] of chat) {
    if (kind === "send" || kind === "hidden") ask(value);
    else if (kind === "steer") {
      if (calls.length) closePart();
      ask(value, true);
    }
    // The reply is stored first here, but its row is newer than the steer.
    else if (kind === "late steer") rows.splice(-1, 0, { role: "user", content: value, steer: true });
    else if (kind === "edit") {
      rows = rows.slice(0, value);
      ask(text);
    } else if (kind === "retry") {
      const at = rows.findLastIndex((row) => row.role === "user");
      const { content } = rows[at]!;
      rows = rows.slice(0, at);
      ask(content as string);
    } else if (kind === "list") todos = { explanation: "", steps: value };
    else if (kind === "task") calls.push({ id: value, tool: "exec_command", status: "done", payload: {} });
    else {
      // A cut turn with no work and no list stores no reply. After a message of the user, no turn stores an empty part.
      const steps: TodoSteps = todos?.steps ?? [];
      if (calls.length || (parts.length ? todos : kind === "done" || steps.length)) closePart();
      const part = parts.findLast((row) => row.todos);
      if (part) {
        const list = part.todos as NonNullable<typeof todos>;
        const open = list.steps.filter((s) => s.status !== "completed");
        const last = list.steps.at(-1);
        if (kind !== "done") part.todos = { ...list, cut_short: true };
        else if (open.length === 1 && open[0] === last && last?.status === "in_progress") {
          part.todos = { ...list, steps: [...list.steps.slice(0, -1), { ...last, status: "completed" }] };
        }
      }
      parts = [];
    }
  }
  return rows.map((row, i) => ({ ...row, id: i + 1, created_at: time(i) }));
}

const [stepDone, stepRuns, stepWaits] = (["completed", "in_progress", "pending"] as const).map(
  (status) => ({ step: status, status }),
) as TodoSteps as [TodoSteps[number], TodoSteps[number], TodoSteps[number]];
const LONE_LAST: TodoSteps = [stepDone, stepRuns];
const OPEN: TodoSteps = [stepRuns, stepWaits];
/** What the plan shows: the statuses, then "note" for an older turn's list, "spin" while the agent works, and the count. */
const FINISHED = ["completed completed"];
const CUT = ["in_progress pending"];

// Each chat runs in one tab, then a second tab opens the stored rows. Both must show the same plan.
const planCases: Array<[name: string, chat: ChatStep[], tasksRun: string[], shown: string[] | null, next?: ChatStep]> = [
  ["a normal end", [["send", "go"], ["list", LONE_LAST], ["done"]], [], null],
  ["a normal end with open steps", [["send", "go"], ["list", OPEN], ["done"]], [], null],
  ["a stop", [["send", "go"], ["list", OPEN], ["stop"]], [], CUT],
  ["a stop on the lone last step", [["send", "go"], ["list", LONE_LAST], ["stop"]], [], ["completed in_progress"]],
  ["a stop after the last step", [["send", "go"], ["list", [stepDone, stepDone]], ["stop"]], [], null],
  ["an error", [["send", "go"], ["list", OPEN], ["error"]], [], CUT],
  ["a stop of a turn with no list", [["send", "go"], ["list", OPEN], ["done"], ["send", "b"], ["stop"]], ["t1"], null],
  ["a hidden turn after a normal end", [["send", "go"], ["list", LONE_LAST], ["done"]], [], [...FINISHED, "spin"], ["hidden", SCREEN_KICKOFF]],
  ["a hidden turn after a stop", [["send", "go"], ["list", OPEN], ["stop"]], [], [...CUT, "spin"], ["hidden", SCREEN_KICKOFF]],
  ["a hidden turn that ended", [["send", "go"], ["list", OPEN], ["done"], ["hidden", SCREEN_KICKOFF], ["done"]], [], null],
  ["a stop of a hidden turn", [["send", "go"], ["list", OPEN], ["done"], ["hidden", SCREEN_KICKOFF], ["stop"]], [], null],
  ["a task of the turn", [["send", "go"], ["task", "t1"], ["list", LONE_LAST], ["done"]], ["t1"], [...FINISHED, "1"]],
  ["a task of the turn that ended", [["send", "go"], ["task", "t1"], ["list", LONE_LAST], ["done"]], [], null],
  ["a task that a hidden turn started", [["send", "go"], ["list", OPEN], ["done"], ["hidden", SCREEN_KICKOFF], ["task", "t1"], ["done"]], ["t1"], [...CUT, "1"]],
  ["a task of an earlier turn", [["send", "a"], ["task", "t1"], ["done"], ["send", "b"], ["list", OPEN], ["done"]], ["t1"], null],
  ["tasks of both turns", [["send", "a"], ["task", "t1"], ["done"], ["send", "b"], ["list", OPEN], ["task", "t2"], ["done"]], ["t1", "t2"], [...CUT, "1"]],
  ["a task, a message during the turn, then a list", [["send", "go"], ["task", "t1"], ["steer", "also"], ["list", LONE_LAST], ["done"]], ["t1"], [...FINISHED, "1"]],
  ["a list, a message during the turn, then a task", [["send", "go"], ["list", OPEN], ["steer", "also"], ["task", "t1"], ["done"]], ["t1"], [...CUT, "1"]],
  ["a list, a message during the turn, then a stop", [["send", "go"], ["list", OPEN], ["steer", "also"], ["task", "t1"], ["stop"]], [], CUT],
  ["a list, two messages during the turn, then an error", [["send", "go"], ["list", OPEN], ["steer", "one"], ["steer", "two"], ["error"]], [], CUT],
  ["a message during the turn, a list, then an error", [["send", "go"], ["steer", "also"], ["list", OPEN], ["error"]], [], CUT],
  ["a message during a hidden turn", [["send", "go"], ["task", "t1"], ["list", OPEN], ["done"], ["hidden", SCREEN_KICKOFF], ["steer", "also"], ["done"]], ["t1"], [...CUT, "1"]],
  ["a message that the app shows after the end", [["send", "go"], ["task", "t1"], ["list", OPEN], ["done"], ["late steer", "also"]], ["t1"], [...CUT, "1"]],
  ["a retry of a stopped turn", [["send", "go"], ["task", "t1"], ["list", OPEN], ["stop"], ["retry"], ["done"]], ["t1"], null],
  ["a retry that makes a new list", [["send", "go"], ["list", OPEN], ["error"], ["retry"], ["task", "t2"], ["list", LONE_LAST], ["done"]], ["t2"], [...FINISHED, "1"]],
  ["a retry of a message during a turn", [["send", "go"], ["task", "t1"], ["list", OPEN], ["steer", "also"], ["stop"], ["retry"], ["done"]], ["t1"], null],
  ["an edit of a stopped turn", [["send", "go"], ["list", OPEN], ["stop"], ["edit", 0, "go on"], ["list", LONE_LAST], ["stop"]], [], ["completed in_progress"]],
  ["an edit of the message after the list", [["send", "a"], ["task", "t1"], ["list", OPEN], ["done"], ["send", "b"], ["done"], ["edit", 2, "c"], ["done"]], ["t1"], null],
  ["the next message", [["send", "go"], ["list", OPEN], ["done"]], [], [...CUT, "note", "spin"], ["send", "next"]],
  ["the next message after a finished list", [["send", "go"], ["list", LONE_LAST], ["done"]], [], null, ["send", "next"]],
];
for (const [name, chat, tasksRun, shown, next] of planCases) {
  test(`the plan is the same in the tab of the turn and in a second tab: ${name}`, async () => {
    const { agent, calls, act, unmount } = await mount();
    let steers = 0;
    const play = async ([kind, value, text]: ChatStep) => {
      const h = calls.at(-1)?.handlers;
      if (kind === "send") await act(() => agent().send(value));
      else if (kind === "hidden") await act(() => agent().send(value, undefined, { hidden: true }));
      else if (kind === "edit") await act(() => void agent().editAndResend(value, text));
      else if (kind === "retry") await act(() => agent().retry());
      else if (kind === "stop") await act(() => agent().stop());
      else if (kind === "error") await act(() => h!.onError!("socket closed"));
      else if (kind === "done") await act(() => h!.onDone!({ ...done, assistant_message: "" }));
      else if (kind === "list") await act(() => h!.onTodoUpdate!({ explanation: "", steps: value }));
      else if (kind === "task") {
        await act(() => h!.onToolStart!({ id: value, tool: "exec_command", arguments: {} }));
        await act(() => h!.onToolEnd!({ id: value, tool: "exec_command", status: "ok", result: "" }));
      } else await act(() => h!.onSteerApplied!({ ids: [`s${++steers}`], text: value }));
      if (kind === "send" || kind === "hidden") {
        await act(() => calls.at(-1)!.handlers.onConversationMeta!({ conversation_id: "c1", title: "go" }));
      }
    };
    const plan = () => {
      const { messages, status } = agent();
      const started = listTurn(messages).flatMap((m) => m.toolCalls ?? []);
      const tasks = started.filter((call) => tasksRun.includes(call.id)).length;
      const state = planState(messages, status === "streaming", tasks);
      if (!state) return null;
      return [
        state.todos.steps.map((s) => s.status).join(" "),
        ...(state.stale ? ["note"] : []),
        ...(state.working ? ["spin"] : []),
        ...(tasks ? [String(tasks)] : []),
      ];
    };
    try {
      for (const step of chat) await play(step);
      if (next) await play(next);
      const live = plan();
      if (next) await play(["stop"]);
      Object.assign(globalThis, {
        storedChat: { id: "c1", title: "go", created_at: time(0), updated_at: time(0), messages: storedRows(chat) },
      });
      const saved = await getConversation("c1");
      await act(() => agent().openConversation("c1", hideKickoffs(saved!.messages)));
      if (next) await play(next);
      assert.deepEqual({ live, reloaded: plan() }, { live: shown, reloaded: shown });
    } finally {
      await unmount();
    }
  });
}

for (const end of ["done", "stop", "error"] as const) {
  for (const action of ["retry", "edit"] as const) {
    for (const count of [1, 2]) {
      test(`a ${action} of message ${count} that the user sent during a turn keeps the reply before it (${end})`, async () => {
        const { agent, calls, act, unmount } = await mount();
        const shape = () =>
          agent().messages.map((m) => [
            m.role,
            m.role === "user" ? m.content : (m.toolCalls ?? []).map((c) => c.id).join(),
            (m.todos?.steps ?? []).map((s) => s.status).join(),
            m.todos?.cutShort ?? false,
          ]);
        const work = async (id: string) => {
          const h = calls.at(-1)!.handlers;
          await act(() => h.onToolStart!({ id, tool: "exec_command", arguments: {} }));
          await act(() => h.onToolEnd!({ id, tool: "exec_command", status: "ok", result: "" }));
          await act(() => h.onTodoUpdate!({ explanation: "", steps: OPEN }));
        };
        const chat: ChatStep[] = [["send", "go"], ["task", "t0"], ["list", OPEN]];
        try {
          await act(() => agent().send("go"));
          await act(() => calls.at(-1)!.handlers.onConversationMeta!({ conversation_id: "c1", title: "go" }));
          await work("t0");
          for (let i = 1; i <= count; i++) {
            await act(() => calls.at(-1)!.handlers.onSteerApplied!({ ids: [`s${i}`], text: `m${i}` }));
            await work(`t${i}`);
            chat.push(["steer", `m${i}`], ["task", `t${i}`], ["list", OPEN]);
          }
          const h = calls.at(-1)!.handlers;
          if (end === "stop") await act(() => agent().stop());
          else if (end === "error") await act(() => h.onError!("socket closed"));
          else await act(() => h.onDone!({ ...done, assistant_message: "" }));
          chat.push([end]);
          const before = shape();
          assert.equal(before.length, 2 + 2 * count);
          if (action === "retry") {
            await act(() => agent().retry());
            chat.push(["retry"]);
          } else {
            await act(() => void agent().editAndResend(2 * count, "new"));
            chat.push(["edit", 2 * count, "new"]);
          }
          await work("again");
          await act(() => calls.at(-1)!.handlers.onDone!({ ...done, assistant_message: "" }));
          chat.push(["task", "again"], ["list", OPEN], ["done"]);
          const live = shape();
          assert.deepEqual(live.slice(0, -2), before.slice(0, -2));
          assert.deepEqual(live.slice(-2).map((row) => row[1]), [action === "edit" ? "new" : `m${count}`, "again"]);
          Object.assign(globalThis, {
            storedChat: { id: "c1", title: "go", created_at: time(0), updated_at: time(0), messages: storedRows(chat) },
          });
          const saved = await getConversation("c1");
          await act(() => agent().openConversation("c1", hideKickoffs(saved!.messages)));
          assert.deepEqual(shape(), live);
        } finally {
          await unmount();
        }
      });
    }
  }
}

test("a cut drops the turns, also when the chat opened again, and the next send is a new turn", async () => {
  const { agent, calls, act, unmount } = await mount();
  const say = async (text: string) => {
    await act(() => agent().send(text));
    await act(() => calls.at(-1)!.handlers.onConversationMeta!({ conversation_id: "c1", title: "a" }));
    await act(() => calls.at(-1)!.handlers.onDone!({ ...done, assistant_message: `re ${text}` }));
  };
  try {
    await say("one");
    await say("two");
    // A chat that opened again during the rewind has another session.
    await act(() => agent().cutMessages({ sessionKey: "gone", conversationId: "c2" }, 0));
    assert.equal(agent().messages.length, 4, "another chat's cut changes nothing");
    await act(() => agent().cutMessages({ sessionKey: "gone", conversationId: "c1" }, 2));
    assert.deepEqual(agent().messages.map((m) => m.content), ["one", "re one"]);
    assert.equal(agent().status, "idle");
    const sent = calls.length;
    await say("three");
    assert.equal(calls.length, sent + 1);
    assert.deepEqual(agent().messages.map((m) => m.content), ["one", "re one", "three", "re three"]);
  } finally {
    await unmount();
  }
});

for (const end of ["done", "error"] as const) {
  test(`a part of a reply that holds only commentary stays beside a message sent during the turn (${end})`, async () => {
    const { agent, calls, act, unmount } = await mount();
    try {
      await act(() => agent().send("go"));
      const h = calls[0]!.handlers;
      const say = (text: string) => act(() => h.onMessagePatch!(text, { phase: "commentary" }));
      await say("first");
      await act(() => h.onSteerApplied!({ ids: ["s1"], text: "also" }));
      await say("second");
      if (end === "error") await act(() => h.onError!("socket closed"));
      else await act(() => h.onDone!({ ...done, assistant_message: "" }));
      assert.deepEqual(
        agent().messages.map((m) => m.commentary ?? m.content),
        ["go", "first", "also", "second"],
      );
    } finally {
      await unmount();
    }
  });
}

test("a failed turn that holds only commentary leaves no bubble, as the server stores no reply", async () => {
  const { agent, calls, act, unmount } = await mount();
  try {
    await act(() => agent().send("go"));
    await act(() => calls[0]!.handlers.onMessagePatch!("first", { phase: "commentary" }));
    await act(() => calls[0]!.handlers.onError!("socket closed"));
    assert.deepEqual(agent().messages.map((m) => m.role), ["user"]);
  } finally {
    await unmount();
  }
});

test("live command output grows on the running call, and tool_end replaces it with the result (SKY-1006)", async () => {
  const { agent, calls, act, unmount } = await mount();
  try {
    await act(() => agent().send("run make"));
    const h = calls[0]!.handlers;
    await act(() => h.onToolStart!({ id: "t1", tool: "exec_command", arguments: { cmd: "make" } }));
    await act(() => h.onToolOutput!({ id: "t1", chunk: "step 1\n", skipped: false }));
    await act(() => h.onToolOutput!({ id: "t1", chunk: "step 2\n", skipped: false }));
    await act(() => h.onToolOutput!({ id: "other", chunk: "lost", skipped: false }));
    const call = () => agent().messages[agent().messages.length - 1]?.toolCalls?.[0];
    assert.equal(call()?.payload?.liveOutput, "step 1\nstep 2\n");

    await act(() => h.onToolOutput!({ id: "t1", chunk: "tail", skipped: true }));
    assert.equal(call()?.payload?.liveOutput, "step 1\nstep 2\n\n…\ntail");

    await act(() => h.onToolEnd!({ id: "t1", tool: "exec_command", status: "ok", result: "Output:\ndone" }));
    assert.equal(call()?.status, "done");
    assert.equal(call()?.payload?.result, "Output:\ndone");
    assert.equal("liveOutput" in (call()?.payload ?? {}), false);

    await act(() => h.onToolOutput!({ id: "t1", chunk: "late", skipped: false }));
    assert.equal("liveOutput" in (call()?.payload ?? {}), false, "no live text after tool_end");
  } finally {
    await unmount();
  }
});

test("a dropped stream fails the running call but keeps its live output (SKY-1006)", async () => {
  const { agent, calls, act, unmount } = await mount();
  try {
    await act(() => agent().send("run make"));
    const h = calls[0]!.handlers;
    await act(() => h.onToolStart!({ id: "t1", tool: "exec_command", arguments: { cmd: "make" } }));
    await act(() => h.onToolOutput!({ id: "t1", chunk: "step 1\n", skipped: false }));
    await act(() => h.onError!("socket closed"));
    const call = agent().messages[agent().messages.length - 1]?.toolCalls?.[0];
    assert.equal(call?.status, "error");
    assert.equal(call?.payload?.liveOutput, "step 1\n");
  } finally {
    await unmount();
  }
});

for (const code of ["connection_lost", undefined]) {
  test(`open work ends as ${code ?? "failed"} on screen, as a reload shows it`, async () => {
    const { agent, calls, act, unmount } = await mount();
    try {
      await act(() => agent().send("one"));
      const h = calls[0]!.handlers;
      await act(() => h.onToolStart!({ id: "a", tool: "subagent", kind: "subagent", arguments: {} }));
      await act(() => h.onToolStart!({ id: "b", tool: "exec_command", kind: "command", arguments: {} }));
      await act(() => h.onError!("the stream ended", code));
      const rows = agent().messages.at(-1)!.toolCalls!;
      const end = code ? ["lost", code] : [undefined, undefined];
      assert.deepEqual(
        rows.map((row) => [row.status, row.payload?.backgroundEnd, row.payload?.backgroundReason]),
        [["error", ...end], [code ? "done" : "error", ...end]],
      );
    } finally {
      await unmount();
    }
  });
}

test("the live output keeps only its newest LIVE_OUTPUT_MAX_CHARS (SKY-1006)", () => {
  const live = tailOutput("a".repeat(LIVE_OUTPUT_MAX_CHARS), "bcd", false);
  assert.equal(live.length, LIVE_OUTPUT_MAX_CHARS);
  assert.ok(live.endsWith("abcd"));
  assert.equal(tailOutput("", "x", true), "\n…\nx");
});

test("a new chat keeps its session key when it gets its id, and a chat switch changes it (SKY-783)", async () => {
  const { agent, calls, act, unmount } = await mount();
  try {
    const first = agent().sessionKey;
    await act(() => agent().send("one"));
    await act(() =>
      calls[0]!.handlers.onConversationMeta!({ conversation_id: "c1", title: "one" }),
    );
    assert.equal(agent().conversationId, "c1");
    assert.equal(agent().sessionKey, first, "a dataset read survives the first reply");
    await act(() => calls[0]!.handlers.onDone!(done));
    await act(() => agent().newSession());
    assert.notEqual(agent().sessionKey, first, "a new chat drops a dataset read");
  } finally {
    await unmount();
  }
});

test("a web chat's first turn names its environment, a later one does not, and the start steps stay on the answer (SKY-1406)", async () => {
  const { agent, calls, act, unmount } = await mount({}, "env-1");
  try {
    await act(() => agent().send("one"));
    assert.equal(calls[0]!.req.environment_id, "env-1");
    const steps = [{ id: "setup", state: "failed", problem: "exit 7" }];
    await act(() => {
      calls[0]!.handlers.onConversationMeta!({ conversation_id: "c1", title: "one" });
      calls[0]!.handlers.onStartSteps!(steps);
      calls[0]!.handlers.onDone!(done);
    });
    assert.deepEqual(agent().messages.at(-1)?.startSteps, steps);
    await act(() => agent().send("two"));
    assert.equal(calls[1]!.req.environment_id, undefined);
  } finally {
    await unmount();
  }
});

test("a start step keeps the time at which it began, and a replayed one has none (SKY-1760)", async () => {
  const { agent, calls, act, unmount } = await mount();
  try {
    await act(() => agent().send("one"));
    const { onConversationMeta, onReplay, onStartSteps } = calls[0]!.handlers;
    const shown = () => agent().messages.at(-1)!.startSteps!;
    await act(() => {
      onConversationMeta!({ conversation_id: "c1", title: "one" });
      onReplay!(true);
      onStartSteps!([
        { id: "setup", state: "active" },
        { id: "sandbox", state: "waiting" },
      ]);
    });
    assert.equal(shown()[0]!.startedAt, undefined);
    const from = Date.now();
    await act(() => {
      onReplay!(false);
      onStartSteps!([
        { id: "setup", state: "done" },
        { id: "sandbox", state: "active" },
      ]);
    });
    const began = shown()[1]!.startedAt!;
    assert.equal(shown()[0]!.startedAt, undefined);
    assert.ok(began >= from);
    await act(() =>
      onStartSteps!([
        { id: "setup", state: "done" },
        { id: "sandbox", state: "done" },
      ]),
    );
    assert.equal(shown()[1]!.startedAt, began);
  } finally {
    await unmount();
  }
});

test("a late title event renames the row and leaves the next turn's edit, status and id alone", async () => {
  const { agent, calls, titles, act, unmount } = await mount();
  try {
    await act(() => agent().send("one"));
    await act(() => {
      calls[0]!.handlers.onConversationMeta!({ conversation_id: "c1", title: "one" });
      calls[0]!.handlers.onDone!(done);
    });
    await act(() => agent().editAndResend(0, "one, edited"));
    assert.deepEqual(calls[1]!.req.edit_user_text, "one");

    await act(() =>
      calls[0]!.handlers.onConversationTitle!({ conversation_id: "c1", title: "Model", cut_title: "one" }),
    );
    assert.deepEqual(titles, [["c1", "Model", "one"]]);
    assert.equal(agent().status, "streaming");
    assert.equal(agent().conversationId, "c1");

    // A retry resends the unsaved edit only while the hook still holds it.
    await act(() => agent().retry());
    assert.equal(calls[2]!.req.edit_user_text, "one");
  } finally {
    await unmount();
  }
});

test("an edit asks the local engine's account, and not the CLI's own list, if the chat can go back", async () => {
  const rollsBack: { current: boolean | undefined } = { current: false };
  const { agent, calls, act, unmount } = await mount({}, null, null, rollsBack);
  const g = globalThis as { toastErrors?: string[] };
  Object.assign(globalThis, { cliCaps: new Set(["rollback"]), cliModel: "cli" });
  g.toastErrors = [];
  const settle = () => act(async () => void (await new Promise((r) => setTimeout(r, 5))));
  try {
    await act(() => agent().send("one"));
    await settle();
    await act(() => calls[0]!.handlers.onDone!(done));
    await act(() => assert.equal(agent().editAndResend(0, "one, edited"), false));
    assert.deepEqual(g.toastErrors, ["agent.cli.rollback_unavailable"]);
    assert.equal(calls.length, 1, "no turn starts");
    Object.assign(globalThis, { cliCaps: new Set(["fork"]) });
    rollsBack.current = true;
    await act(() => void agent().editAndResend(0, "one, edited"));
    await settle();
    assert.equal(calls.length, 2, "the engine's yes lets the edit go");
  } finally {
    Object.assign(globalThis, { cliCaps: undefined, cliModel: undefined });
    await unmount();
  }
});

test("a CLI that cannot roll back refuses an edit, as T3's Muse does, and leaves a retry to the server", async () => {
  const { agent, calls, act, unmount } = await mount();
  const g = globalThis as { toastErrors?: string[] };
  Object.assign(globalThis, { cliCaps: new Set(["fork"]), cliModel: "cli" });
  g.toastErrors = [];
  const settle = () =>
    React.act(async () => {
      for (let i = 0; i < 5; i++) await new Promise((r) => setTimeout(r, 0));
    });
  try {
    await act(() => agent().send("one"));
    await settle();
    await act(() => calls[0]!.handlers.onDone!(done));
    let kept: boolean | void = undefined;
    await act(() => {
      kept = agent().editAndResend(0, "one, edited");
    });
    assert.equal(kept, false, "the edit stays open");
    assert.equal(calls.length, 1, "no turn starts");
    assert.deepEqual(g.toastErrors, ["agent.cli.rollback_unavailable"]);
    assert.equal(agent().messages.length, 2, "the history stays");
    // A failed turn leaves no CLI session, so the server lets the retry replay the kept turns.
    await act(() => agent().retry());
    await settle();
    assert.equal(calls.length, 2, "the retry starts a turn");
    assert.equal(calls[1]!.req.regenerate, true);
  } finally {
    Object.assign(globalThis, { cliCaps: undefined, cliModel: undefined });
    delete g.toastErrors;
    await unmount();
  }
});

test("the context meter stays for a follow-up and resets for a retry or an edit", async () => {
  const { agent, calls, act, unmount } = await mount();
  const usage = {
    usedTokens: 900,
    contextWindow: 1000,
    inputTokens: null,
    cachedInputTokens: null,
    outputTokens: null,
    costUsd: null,
  };
  try {
    await act(() => agent().send("one"));
    await act(() => calls[0]!.handlers.onContextUsage!(usage));
    await act(() => calls[0]!.handlers.onDone!(done));
    await act(() => agent().send("two"));
    assert.deepEqual(agent().contextUsage, usage, "a follow-up keeps the meter");
    await act(() => calls[1]!.handlers.onDone!(done));
    await act(() => agent().retry());
    assert.equal(agent().contextUsage, null, "a retry resets it");
    await act(() => calls[2]!.handlers.onContextUsage!(usage));
    await act(() => calls[2]!.handlers.onDone!(done));
    await act(() => void agent().editAndResend(0, "one, edited"));
    assert.equal(agent().contextUsage, null, "an edit resets it");
    // With no pick, a local CLI turn reports the CLI model that the chip shows; the meter stays.
    Object.assign(globalThis, { cliTurnModel: "cli/default" });
    await act(() => calls[3]!.handlers.onContextUsage!(usage));
    await act(() => calls[3]!.handlers.onDone!({ ...done, model: "cli/default" }));
    await act(() => agent().send("three"));
    assert.deepEqual(agent().contextUsage, usage, "a follow-up on the shown CLI model keeps the meter");
    await act(() => agent().setModel("codex/gpt-5"));
    assert.equal(agent().contextUsage, null, "another model on the chip hides the old CLI's meter");
    await act(() => agent().setModel(null));
    assert.deepEqual(agent().contextUsage, usage, "the reporting model on the chip shows it again");
  } finally {
    delete (globalThis as { cliTurnModel?: string }).cliTurnModel;
    await unmount();
  }
});

test("a new stream closes the oldest title tail when the connections would pass the cap", async () => {
  const { agent, calls, act, unmount } = await mount();
  try {
    await act(() => agent().send("one"));
    await act(() => calls[0]!.handlers.onDone!(done));
    for (let i = 0; i < 3; i++) {
      await act(() => agent().newSession());
      await act(() => agent().send(`chat ${i}`));
    }
    assert.equal(calls.length, 4);
    assert.equal(calls[0]!.handlers.signal.aborted, false);

    await act(() => agent().newSession());
    await act(() => agent().send("chat 3"));
    assert.equal(calls.length, 5);
    assert.equal(calls[0]!.handlers.signal.aborted, true);
    assert.equal(calls.slice(1).some((c) => c.handlers.signal.aborted), false);
  } finally {
    await unmount();
  }
});

test("a stream that ends in an error but stays open counts against the cap", async () => {
  const { agent, calls, act, unmount } = await mount();
  try {
    await act(() => agent().send("one"));
    await act(() => calls[0]!.handlers.onError!("model failed"));
    for (let i = 0; i < 4; i++) {
      await act(() => agent().newSession());
      await act(() => agent().send(`chat ${i}`));
    }
    assert.equal(calls.length, 5);
    assert.equal(calls[0]!.handlers.signal.aborted, true);
  } finally {
    await unmount();
  }
});

test("a user's stop reaches the server before the stream closes, and an unmount sends none", async () => {
  const g = globalThis as { turnStops?: unknown[][]; turnStopGate?: Promise<void> };
  g.turnStops = [];
  let answer = () => {};
  g.turnStopGate = new Promise((resolve) => (answer = resolve));
  const { agent, calls, act, unmount } = await mount();
  try {
    await act(() => agent().send("one"));
    await act(() => calls[0]!.handlers.onConversationMeta!({ conversation_id: "c1", title: "one" }));
    await act(() => calls[0]!.handlers.onToolStart!({ id: "t1", tool: "exec_command", arguments: {} }));
    await act(() => agent().stop());
    assert.equal(agent().status, "idle", "the chat does not wait for the server");
    assert.deepEqual(g.turnStops, [[calls[0]!.req.steer_key, "local"]]);
    assert.equal(calls[0]!.handlers.signal.aborted, false, "a close before the stop would read as a lost connection");
    await act(() => answer());
    assert.equal(calls[0]!.handlers.signal.aborted, true);

    // A turn that the server did not start has nothing to stop, and must not start later.
    await act(() => agent().send("two"));
    await act(() => agent().stop());
    assert.equal(calls[1]!.handlers.signal.aborted, true);

    await act(() => agent().send("three"));
    await act(() => calls[2]!.handlers.onConversationMeta!({ conversation_id: "c1", title: "one" }));
  } finally {
    await unmount();
    delete g.turnStopGate;
  }
  assert.equal(calls[2]!.handlers.signal.aborted, true);
  assert.equal(g.turnStops.length, 1);
});

test("a stop that gets no answer still closes the stream", async (t) => {
  const g = globalThis as { turnStopGate?: Promise<void> };
  g.turnStopGate = new Promise(() => {});
  const { agent, calls, act, unmount } = await mount();
  try {
    await act(() => agent().send("one"));
    await act(() => calls[0]!.handlers.onConversationMeta!({ conversation_id: "c1", title: "one" }));
    t.mock.timers.enable({ apis: ["setTimeout"] });
    agent().stop();
    assert.equal(calls[0]!.handlers.signal.aborted, false);
    t.mock.timers.tick(2_000);
    assert.equal(calls[0]!.handlers.signal.aborted, true);
  } finally {
    t.mock.timers.reset();
    delete g.turnStopGate;
    await unmount();
  }
});

test("unmount closes the open title tails", async () => {
  const { agent, calls, act, unmount } = await mount();
  await act(() => agent().send("one"));
  await act(() => calls[0]!.handlers.onDone!(done));
  assert.equal(calls[0]!.handlers.signal.aborted, false);
  await unmount();
  assert.equal(calls[0]!.handlers.signal.aborted, true);
});

test("a new chat's stream that closes before its title asks to read the title again", async () => {
  const { agent, calls, missed, act, unmount } = await mount();
  try {
    await act(() => agent().send("one"));
    await act(() => calls[0]!.handlers.onConversationMeta!({ conversation_id: "c1", title: "one" }));
    await act(() => agent().stop());
    await act(() => calls[0]!.close());
    assert.deepEqual(missed, [["c1", "one"]]);

    // A stream that got its title, or a later turn of a saved chat, asks nothing.
    await act(() => agent().newSession());
    await act(() => agent().send("two"));
    await act(() => {
      calls[1]!.handlers.onConversationMeta!({ conversation_id: "c2", title: "two" });
      calls[1]!.handlers.onConversationTitle!({ conversation_id: "c2", title: "T", cut_title: "two" });
      calls[1]!.handlers.onDone!(done);
    });
    await act(() => calls[1]!.close());
    await act(() => agent().send("again"));
    await act(() => {
      calls[2]!.handlers.onConversationMeta!({ conversation_id: "c2", title: "T" });
      calls[2]!.handlers.onDone!(done);
    });
    await act(() => calls[2]!.close());
    assert.deepEqual(missed, [["c1", "one"]]);
  } finally {
    await unmount();
  }
});

test("an empty title event ends the wait: no title read and no rename", async () => {
  const { agent, calls, titles, missed, act, unmount } = await mount();
  try {
    await act(() => agent().send("one"));
    await act(() => {
      calls[0]!.handlers.onConversationMeta!({ conversation_id: "c1", title: "one" });
      calls[0]!.handlers.onDone!(done);
      calls[0]!.handlers.onConversationTitle!({ conversation_id: "c1", title: "", cut_title: "one" });
    });
    await act(() => calls[0]!.close());
    assert.deepEqual(missed, []);
    assert.deepEqual(titles, []);
  } finally {
    await unmount();
  }
});

test("an unmount during the title wait asks no title read", async () => {
  const { agent, calls, missed, act, unmount } = await mount();
  await act(() => agent().send("one"));
  await act(() => {
    calls[0]!.handlers.onConversationMeta!({ conversation_id: "c1", title: "one" });
    calls[0]!.handlers.onDone!(done);
  });
  await unmount();
  calls[0]!.close();
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.deepEqual(missed, []);
});

test("a new chat with no cut title asks no title read", async () => {
  const { agent, calls, missed, act, unmount } = await mount();
  try {
    // The setup wizard kickoff starts a chat with an empty title; the server makes no title for it.
    await act(() => agent().send("one"));
    await act(() => {
      calls[0]!.handlers.onConversationMeta!({ conversation_id: "c1", title: "" });
      calls[0]!.handlers.onDone!(done);
    });
    await act(() => calls[0]!.close());
    assert.deepEqual(missed, []);
  } finally {
    await unmount();
  }
});

test("capacity errors count up, and done or another error resets the count and the reconnect notice", async () => {
  const { agent, calls, act, unmount } = await mount();
  try {
    await act(() => agent().send("one"));
    await act(() => calls[0]!.handlers.onError!("busy", "capacity"));
    assert.equal(agent().capacityFailures, 1);
    assert.equal(agent().error, "agent.error.capacity");

    await act(() => agent().retry());
    await act(() => calls[1]!.handlers.onError!("busy", "capacity"));
    assert.equal(agent().capacityFailures, 2);

    await act(() => agent().retry());
    await act(() => calls[2]!.handlers.onReconnect!({ attempt: 1, maxAttempts: 5 }));
    assert.deepEqual(agent().reconnect, { attempt: 1, maxAttempts: 5 });
    await act(() => calls[2]!.handlers.onError!("model failed"));
    assert.equal(agent().capacityFailures, 0);
    assert.equal(agent().reconnect, null);

    await act(() => agent().retry());
    await act(() => calls[3]!.handlers.onError!("busy", "capacity"));
    assert.equal(agent().capacityFailures, 1);
    await act(() => agent().retry());
    await act(() => calls[4]!.handlers.onDone!(done));
    assert.equal(agent().capacityFailures, 0);
  } finally {
    await unmount();
  }
});

test("a capacity error after a tool call gets no automatic retry", async () => {
  const { agent, calls, act, unmount } = await mount();
  try {
    await act(() => agent().send("one"));
    await act(() => calls[0]!.handlers.onError!("busy", "capacity"));
    assert.equal(agent().capacityFailures, 1);

    await act(() => agent().retry());
    await act(() =>
      calls[1]!.handlers.onToolStart!({ id: "t1", tool: "list_jobs", arguments: {} }),
    );
    await act(() => calls[1]!.handlers.onError!("busy", "capacity"));
    assert.equal(agent().errorCode, "capacity");
    assert.equal(agent().error, "agent.error.capacity");
    assert.equal(agent().capacityFailures, 0);
  } finally {
    await unmount();
  }
});

test("a turn sends each original's card id, and an edit keeps the original of each card left (SKY-782)", async () => {
  const { agent, calls, act, unmount } = await mount();
  const block = (id: string) =>
    `<attached_file name="a.pdf" id="${id}">\ntext\n</attached_file>\n\n`;
  const doc = (id: string, card: string) => ({
    id,
    name: "a.pdf",
    kind: "document" as const,
    url: "",
    card,
  });
  try {
    await act(() =>
      agent().send(`${block("c-1")}${block("c-2")}look`, undefined, {
        media: [doc("m-1", "c-1"), doc("m-2", "c-2"), doc("m-3", "c-3")],
      }),
    );
    // The original of a card that is not in the text stays out.
    assert.deepEqual(calls[0]!.req.media_ids, ["m-1", "m-2"]);
    assert.deepEqual(calls[0]!.req.media_cards, { "m-1": "c-1", "m-2": "c-2" });
    await act(() => {
      calls[0]!.handlers.onConversationMeta!({ conversation_id: "c1", title: "look" });
      calls[0]!.handlers.onDone!(done);
    });
    await act(() => agent().editAndResend(0, `${block("c-2")}look`));
    assert.deepEqual(calls[1]!.req.media_ids, ["m-2"]);
    assert.deepEqual(calls[1]!.req.media_cards, { "m-2": "c-2" });
  } finally {
    await unmount();
  }
});

test("an edit of a message from before card ids keeps no original of a name whose counts differ (SKY-782)", async () => {
  const { agent, calls, act, unmount } = await mount();
  const block = `<attached_file name="report.pdf">\ntext\n</attached_file>\n\n`;
  const doc = (id: string) => ({ id, name: "report.pdf", kind: "document" as const, url: "" });
  try {
    await act(() =>
      agent().send(`${block}${block}look`, undefined, { media: [doc("m-a"), doc("m-b")] }),
    );
    assert.deepEqual(calls[0]!.req.media_ids, ["m-a", "m-b"]);
    await act(() => {
      calls[0]!.handlers.onConversationMeta!({ conversation_id: "c1", title: "look" });
      calls[0]!.handlers.onDone!(done);
    });
    // One of two same-name blocks left: no one can tell whose original stays.
    await act(() => agent().editAndResend(0, `${block}look`));
    assert.equal(calls[1]!.req.media_ids, undefined, "no original goes");
  } finally {
    await unmount();
  }
});

test("an edit that drops a file's block also drops that file's original, and a retry keeps it out", async () => {
  const { agent, calls, act, unmount } = await mount();
  const block = (name: string) => `<attached_file name="${name}">\ntext\n</attached_file>\n\n`;
  const doc = (id: string, name: string) => ({ id, name, kind: "document" as const, url: "" });
  try {
    await act(() =>
      agent().send(`${block("a.pdf")}${block("b.docx")}look`, undefined, {
        media: [doc("m-a", "a.pdf"), doc("m-b", "b.docx")],
      }),
    );
    assert.deepEqual(calls[0]!.req.media_ids, ["m-a", "m-b"]);
    await act(() => {
      calls[0]!.handlers.onConversationMeta!({ conversation_id: "c1", title: "look" });
      calls[0]!.handlers.onDone!(done);
    });

    await act(() => agent().editAndResend(0, `${block("b.docx")}look`));
    assert.deepEqual(calls[1]!.req.media_ids, ["m-b"]);
    assert.deepEqual(agent().messages[0]?.media?.map((m) => m.id), ["m-b"]);

    await act(() => agent().retry());
    assert.deepEqual(calls[2]!.req.media_ids, ["m-b"]);
  } finally {
    await unmount();
  }
});

// SKY-777: a dropped placeholder must not push a later thinking row one tool late.
for (const drop of ["pending clear", "stop"] as const) {
  test(`a thinking segment keeps its place when a ${drop} drops a placeholder before it`, async () => {
    const { agent, calls, act, unmount } = await mount();
    try {
      await act(() => agent().send("go"));
      const h = calls[0]!.handlers;
      await act(() => h.onToolStart!({ id: "t1", tool: "list_jobs", arguments: {} }));
      await act(() => h.onToolPending!({ tool: "edit" }));
      await act(() => h.onReasoningPatch!("Check the jobs."));
      await act(() => (drop === "stop" ? agent().stop() : h.onToolPendingClear!()));
      const last = agent().messages[agent().messages.length - 1];
      assert.deepEqual(last?.toolCalls?.map((c) => c.id), ["t1"]);
      assert.equal(last?.thinkingSegments?.[0]?.toolsBefore, 1);
    } finally {
      await unmount();
    }
  });
}

// SKY-1059: an artifact call's streamed text reaches its placeholder row, and only that row.
test("an artifact call's streamed content fills its placeholder row until its start replaces it", async () => {
  const { agent, calls, act, unmount } = await mount();
  const rows = () => agent().messages[agent().messages.length - 1]?.toolCalls ?? [];
  const content = (id: string) =>
    (rows().find((c) => c.id === id)?.payload?.arguments as { content?: string } | undefined)?.content;
  try {
    await act(() => agent().send("go"));
    const h = calls[0]!.handlers;
    await act(() => h.onToolPending!({ tool: "list_models", index: 0 }));
    await act(() => h.onToolPending!({ tool: "create_artifact", index: 1 }));
    await act(() => h.onToolArgsPatch!({ index: 1, tool: "create_artifact", chunk: "<p>שלו" }));
    await act(() => h.onToolArgsPatch!({ index: 1, tool: "create_artifact", chunk: "ם</p>" }));
    await act(() => h.onToolArgsPatch!({ index: 7, tool: "create_artifact", chunk: "nobody" }));
    assert.equal(content("pending:1"), "<p>שלום</p>");
    assert.equal(rows().find((c) => c.id === "pending:0")?.payload, undefined, "the other row stays as it was");
    await act(() =>
      h.onToolStart!({ id: "t1", tool: "create_artifact", reason: "", arguments: { title: "P", content: "<p>full</p>" } }),
    );
    assert.equal(content("t1"), "<p>full</p>", "the full arguments replace the streamed text");
    assert.equal(rows().find((c) => c.id === "pending:1"), undefined);
  } finally {
    await unmount();
  }
});

test("a step start forgets the pending rows, so a later patch for the same index changes nothing", async () => {
  const { agent, calls, act, unmount } = await mount();
  try {
    await act(() => agent().send("go"));
    const h = calls[0]!.handlers;
    await act(() => h.onToolPending!({ tool: "create_artifact", index: 0 }));
    await act(() => h.onToolArgsPatch!({ index: 0, tool: "create_artifact", chunk: "old" }));
    await act(() => h.onToolPendingClear!());
    await act(() => h.onToolArgsPatch!({ index: 0, tool: "create_artifact", chunk: "stale" }));
    await act(() => h.onToolPending!({ tool: "create_artifact", index: 0 }));
    await act(() => h.onToolArgsPatch!({ index: 0, tool: "create_artifact", chunk: "new" }));
    const last = agent().messages[agent().messages.length - 1];
    assert.deepEqual(
      last?.toolCalls?.map((c) => [c.id, (c.payload?.arguments as { content?: string })?.content]),
      [["pending:1", "new"]],
    );
  } finally {
    await unmount();
  }
});

test("an override's undefined key drops an older sticky value, then lets the wizard's value through (SKY-1060)", async () => {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  const calls: Call[] = [];
  Object.assign(globalThis, { agentTestCalls: calls });
  const agent: { current: Agent | null } = { current: null };
  function Probe({ wizardState }: { wizardState: Record<string, unknown> }) {
    agent.current = useGeneralistAgent({ wizardState: wizardState as never, trustMode: "supervised" });
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  const show = (wizardState: Record<string, unknown>) =>
    React.act(async () => root.render(React.createElement(Probe, { wizardState })));
  const act = (fn: () => void) => React.act(async () => fn());
  const sent = (i: number) => calls[i]!.req.wizard_state as Record<string, unknown>;
  try {
    await show({});
    await act(() => agent.current!.send("upload", { staged_dataset_id: "up-1" }));
    await act(() => calls[0]!.handlers.onDone!(done));
    await act(() =>
      agent.current!.send("pick", { source_dataset_id: "lib-1", staged_dataset_id: undefined }),
    );
    await act(() => calls[1]!.handlers.onDone!(done));
    assert.equal(sent(1).staged_dataset_id, undefined, "the pick drops the upload's id");
    assert.equal(sent(1).source_dataset_id, "lib-1");
    // The agent then stages a sample, which the wizard snapshot carries.
    await show({ staged_dataset_id: "sample-1" });
    await act(() => agent.current!.send("next"));
    assert.equal(sent(2).staged_dataset_id, "sample-1");
  } finally {
    await React.act(async () => root.unmount());
  }
});

test("several approvals wait at once, and each answer settles only its own call (SKY-1293)", async () => {
  const { agent, calls, act, unmount } = await mount();
  const g = globalThis as { approvalCalls?: unknown[][]; approvalOk?: boolean };
  g.approvalCalls = [];
  try {
    await act(() => agent().send("fix it"));
    const h = calls[0]!.handlers;
    const ask = (id: string, kind: string) => ({ id, tool: "Bash", arguments: {}, kind, title: id });
    await act(() => h.onPendingApproval!(ask("a1", "command")));
    await act(() => h.onPendingApproval!(ask("a2", "file_change")));
    await act(() => h.onPendingApproval!(ask("a2", "file_change")));
    assert.deepEqual(agent().pendingApprovals.map((pa) => pa.id), ["a1", "a2"]);
    assert.deepEqual(agent().waitingRequests, [
      { id: "a1", shown: true },
      { id: "a2", shown: true },
    ]);

    await act(() => void agent().confirmApproval("a2", true));
    assert.deepEqual(g.approvalCalls[0]?.slice(0, 2), ["a2", true]);
    assert.deepEqual(agent().pendingApprovals.map((pa) => pa.id), ["a1"]);

    // A failed answer puts its card back; the other cards stay.
    await act(() => h.onPendingApproval!(ask("a3", "file_read")));
    g.approvalOk = false;
    await act(() => agent().confirmApproval("a1", false));
    assert.deepEqual(agent().pendingApprovals.map((pa) => pa.id).sort(), ["a1", "a3"]);
    g.approvalOk = true;

    // The server's resolve removes only the call it names.
    await act(() => h.onApprovalResolved!({ id: "a3", tool: "Bash", approved: true }));
    assert.deepEqual(agent().pendingApprovals.map((pa) => pa.id), ["a1"]);
    // A call that ends with no resolve, as a stopped subagent's call does, takes its card away.
    await act(() => h.onPendingApproval!(ask("a4", "command")));
    await act(() => h.onToolEnd!({ id: "a4", tool: "Bash", status: "error", result: "cancelled" }));
    assert.deepEqual(agent().pendingApprovals.map((pa) => pa.id), ["a1"]);
    await act(() => void agent().confirmApproval("missing", true));
    assert.equal(g.approvalCalls.length, 2);
  } finally {
    delete g.approvalCalls;
    delete g.approvalOk;
    await unmount();
  }
});

test("Cancel turn declines the approval and stops the turn; a subagent stop stops only that running subagent", async () => {
  const { agent, calls, act, unmount } = await mount();
  const g = globalThis as { approvalCalls?: unknown[][]; subagentStops?: string[]; subagentStopOutcome?: string };
  g.subagentStops = [];
  g.approvalCalls = [];
  try {
    await act(() => agent().send("fix it"));
    const h = calls[0]!.handlers;
    await act(() => h.onPendingApproval!({ id: "a1", tool: "Bash", arguments: {}, kind: "command", title: "a1" }));
    await act(() => void agent().cancelApproval("a1"));
    assert.deepEqual(g.approvalCalls[0], ["a1", false, "local", { scope: "cancel" }]);
    assert.equal(h.signal.aborted, true);

    await act(() => agent().send("again"));
    const h2 = calls[1]!.handlers;
    await act(() => h2.onToolStart!({ id: "s1", tool: "Task", arguments: {}, kind: "subagent" }));
    await act(() => void agent().stopSubagent("missing"));
    assert.deepEqual(g.subagentStops, []);
    await act(() => void agent().stopSubagent("s1"));
    assert.deepEqual(g.subagentStops, ["s1"]);
    assert.equal(h2.signal.aborted, false, "the turn goes on");
    // A CLI that did not stop the subagent: the turn stops, as the user asked to stop that work.
    g.subagentStopOutcome = "failed";
    await act(() => void agent().stopSubagent("s1"));
    assert.equal(h2.signal.aborted, true);
  } finally {
    delete g.approvalCalls;
    delete g.subagentStops;
    delete g.subagentStopOutcome;
    await unmount();
  }
});

test("no approval or question card outlives the stream that would act on its answer", async () => {
  const { agent, calls, act, unmount } = await mount();
  const g = globalThis as { approvalCalls?: unknown[][] };
  g.approvalCalls = [];
  const ask = (id: string) => ({ id, tool: "Bash", arguments: {}, kind: "command", title: id });
  const question = { requestId: "q1", questions: [{ id: "x", question: "Which?", options: [] }] };
  try {
    await act(() => agent().send("fix it"));
    const h = calls[0]!.handlers;
    await act(() => h.onPendingApproval!(ask("a1")));
    await act(() => h.onPendingApproval!(ask("a2")));
    await act(() => h.onApprovalExpired!("a2"));
    assert.deepEqual(agent().pendingApprovals.map((pa) => pa.id), ["a1"]);
    await act(() => h.onDone!({ assistant_message: "ok", model: null, served_model: null, stats: null }));
    assert.deepEqual(agent().pendingApprovals, []);

    await act(() => agent().send("again"));
    const h2 = calls[1]!.handlers;
    await act(() => h2.onPendingApproval!(ask("b1")));
    await act(() => h2.onPendingApproval!(ask("b2")));
    await act(() => h2.onUserInputRequest!(question));
    await act(() => void agent().cancelApproval("b1"));
    assert.deepEqual(agent().pendingApprovals, []);
    assert.deepEqual(agent().pendingInputs, []);
  } finally {
    delete g.approvalCalls;
    await unmount();
  }
});

test("Cancel turn stops the approval's own chat, even after a switch to another chat", async () => {
  const { agent, calls, act, unmount } = await mount();
  const g = globalThis as { approvalCalls?: unknown[][]; approvalGate?: Promise<void> };
  g.approvalCalls = [];
  let open!: () => void;
  g.approvalGate = new Promise((resolve) => {
    open = resolve;
  });
  try {
    await act(() => agent().send("fix it"));
    const a = calls[0]!.handlers;
    await act(() => a.onPendingApproval!({ id: "a1", tool: "Bash", arguments: {}, kind: "command", title: "a1" }));
    let cancelled!: Promise<void>;
    await act(() => {
      cancelled = agent().cancelApproval("a1");
    });
    await act(() => agent().newSession());
    await act(() => agent().send("other chat"));
    const b = calls[1]!.handlers;
    open();
    await React.act(async () => cancelled);
    assert.equal(a.signal.aborted, true);
    assert.equal(b.signal.aborted, false);
  } finally {
    delete g.approvalCalls;
    delete g.approvalGate;
    await unmount();
  }
});

test("Cancel turn does not stop the next turn when its own turn ended during the decline", async () => {
  const { agent, calls, act, unmount } = await mount();
  const g = globalThis as { approvalCalls?: unknown[][]; approvalGate?: Promise<void> };
  g.approvalCalls = [];
  let open!: () => void;
  g.approvalGate = new Promise((resolve) => {
    open = resolve;
  });
  try {
    await act(() => agent().send("fix it"));
    const a = calls[0]!;
    await act(() => a.handlers.onPendingApproval!({ id: "a1", tool: "Bash", arguments: {}, kind: "command", title: "a1" }));
    let cancelled!: Promise<void>;
    await act(() => {
      cancelled = agent().cancelApproval("a1");
    });
    await act(() => {
      a.handlers.onDone!(done);
      a.close();
    });
    await act(() => agent().send("next"));
    const b = calls[1]!.handlers;
    open();
    await React.act(async () => cancelled);
    assert.equal(b.signal.aborted, false);
  } finally {
    delete g.approvalCalls;
    delete g.approvalGate;
    await unmount();
  }
});

test("a failed approval answer brings no card back to a turn that ended meanwhile", async () => {
  const { agent, calls, act, unmount } = await mount();
  const g = globalThis as { approvalCalls?: unknown[][]; approvalOk?: boolean; approvalGate?: Promise<void> };
  g.approvalCalls = [];
  g.approvalOk = false;
  let open!: () => void;
  g.approvalGate = new Promise((resolve) => {
    open = resolve;
  });
  try {
    await act(() => agent().send("fix it"));
    const a = calls[0]!;
    await act(() => a.handlers.onPendingApproval!({ id: "a1", tool: "Bash", arguments: {}, kind: "command", title: "a1" }));
    let answered!: Promise<void>;
    await act(() => {
      answered = agent().confirmApproval("a1", true);
    });
    await act(() => {
      a.handlers.onDone!(done);
      a.close();
    });
    open();
    await React.act(async () => answered);
    assert.deepEqual(agent().pendingApprovals, []);
  } finally {
    delete g.approvalCalls;
    delete g.approvalOk;
    delete g.approvalGate;
    await unmount();
  }
});

test("the activity label names what the turn still waits for", async () => {
  const { agent, calls, act, unmount } = await mount();
  const ask = (id: string) => ({ id, tool: "Bash", arguments: {}, kind: "command", title: id });
  const waitingApproval = "auto.features.agent.panel.hooks.use.generalist.agent.literal.2";
  try {
    await act(() => agent().send("fix it"));
    const h = calls[0]!.handlers;
    await act(() => h.onPendingApproval!(ask("a1")));
    await act(() => h.onPendingApproval!(ask("a2")));
    await act(() => h.onApprovalResolved!({ id: "a1", tool: "Bash", approved: true }));
    assert.equal(agent().statusLabel, waitingApproval, "a2 still waits");
    await act(() => h.onUserInputRequest!({ requestId: "q1", questions: [{ id: "x", question: "Which?", options: [] }] }));
    assert.equal(agent().statusLabel, waitingApproval, "the approval comes first");
    // Claude Code runs calls in parallel, so a call can start and end while an approval waits.
    await act(() => h.onToolStart!({ id: "c1", tool: "Read", arguments: {} } as never));
    assert.equal(agent().statusLabel, waitingApproval, "a parallel call start keeps the wait");
    await act(() => h.onToolEnd!({ id: "c1", tool: "Read", status: "ok", result: "" } as never));
    assert.equal(agent().statusLabel, waitingApproval, "a parallel call end keeps the wait");
    await act(() => h.onApprovalExpired!("a2"));
    assert.equal(agent().statusLabel, "agent.input.waiting");
    await act(() => h.onMessagePatch!("partial"));
    assert.equal(agent().statusLabel, "agent.input.waiting", "reply text keeps the question wait");
    await act(() => h.onUserInputResolved!("q1"));
    assert.equal(agent().statusLabel, "auto.features.agent.panel.hooks.use.generalist.agent.literal.3");
  } finally {
    await unmount();
  }
});

test("the turn model stays the model the turn started with after a chip change", async () => {
  const { agent, act, unmount } = await mount();
  try {
    await act(() => agent().setModel("codex/gpt-5"));
    await act(() => agent().send("fix it"));
    await act(() => agent().setModel("claude/sonnet"));
    assert.equal(agent().turnModel, "codex/gpt-5");
  } finally {
    await unmount();
  }
});

test("a turn with no pick keeps the first model row after a later pick", async () => {
  const { agent, act, unmount } = await mount();
  try {
    await act(() => agent().setModel(null));
    await act(() => agent().send("fix it"));
    await act(() => agent().setModel("codex/gpt-5"));
    // "" names no row, so the panel uses the first row, which the turn ran.
    assert.equal(agent().turnModel, "");
  } finally {
    await unmount();
  }
});

test("a stored chat keeps its plan mode after a switch to another chat and back", async () => {
  const { agent, act, unmount } = await mount();
  const loaded = [
    { role: "user", content: "x" },
    { role: "assistant", content: "y" },
  ] as never;
  try {
    await act(() => agent().openConversation("local:a", loaded));
    await act(() => agent().setInteractionMode("plan"));
    await act(() => agent().openConversation("local:b", [] as never));
    assert.equal(agent().interactionMode, "default");
    let back = false;
    await act(() => {
      back = agent().activateConversation("local:a");
    });
    assert.equal(back, true);
    assert.equal(agent().interactionMode, "plan");
  } finally {
    await unmount();
  }
});

test("a chat keeps its Codex goal after a switch to another chat and back", async () => {
  const { agent, calls, act, unmount } = await mount();
  try {
    await act(() => agent().send("fix it"));
    const h = calls[0]!.handlers;
    await act(() => h.onConversationMeta!({ conversation_id: "c1", title: "one" }));
    await act(() => h.onGoalUpdate!({ objective: "Ship it", status: "active" } as never));
    await act(() => h.onDone!(done));
    await act(() => agent().openConversation("local:b", [] as never));
    let back = false;
    await act(() => {
      back = agent().activateConversation("c1");
    });
    assert.equal(back, true);
    assert.equal(agent().goal?.objective, "Ship it");
  } finally {
    await unmount();
  }
});

test("a chat whose goal was cleared leaves memory after a switch", async () => {
  const { agent, calls, act, unmount } = await mount();
  try {
    await act(() => agent().send("fix it"));
    const h = calls[0]!.handlers;
    await act(() => h.onConversationMeta!({ conversation_id: "c1", title: "one" }));
    await act(() => h.onGoalUpdate!({ objective: "", status: "active" } as never));
    await act(() => h.onDone!(done));
    await act(() => agent().openConversation("local:b", [] as never));
    let back = true;
    await act(() => {
      back = agent().activateConversation("c1");
    });
    assert.equal(back, false);
  } finally {
    await unmount();
  }
});

/** The message of a request, with ⟦ ⟧ around what the request says the user did not write. */
function marked(call: { req: Record<string, unknown> } | undefined): string {
  const text = call?.req.user_message as string;
  return show({ text, modelParts: partsFromWire(text, call?.req.model_parts) });
}

test("the chat holds clean text, and each later request names what the user did not write", async () => {
  const { agent, calls, act, unmount } = await mount();
  const plan = "# Plan\n- run $deploy";
  const sent = `Do this:\n⟦${plan}⟧`;
  const end = () =>
    act(() => {
      calls.at(-1)!.handlers.onDone!(done);
      calls.at(-1)!.close();
    });
  try {
    await act(() => agent().send(written(sent)));
    // The bubble shows and copies this text, so a mark in it would break the plan's heading and list.
    assert.equal(agent().messages[0]!.content, `Do this:\n${plan}`);
    assert.equal(marked(calls[0]), sent);
    await end();
    await act(() => agent().retry());
    assert.equal(marked(calls[1]), sent);
    await end();
    await act(() => void agent().editAndResend(0, written("Do this:\n# Plan\n- run ⟦$deploy⟧ and $mine")));
    assert.equal(marked(calls[2]), "Do this:\n# Plan\n- run ⟦$deploy⟧ and $mine");
    await act(() => calls[2]!.handlers.onSteerApplied!({ ids: ["s1"], text: "> $lint?\nNo", modelParts: [[2, 8]] }));
    await end();
    await act(() => agent().send("go on"));
    assert.deepEqual(calls[3]!.req.model_parts, undefined);
    const users = (calls[3]!.req.chat_history as { role: string; content: string; model_parts?: [number, number][] }[]).filter(
      (turn) => turn.role === "user",
    );
    assert.equal(users[0]!.content, `Do this:\n${plan} and $mine`);
    assert.deepEqual(users[0]!.model_parts, [[22, 29]]);
    assert.deepEqual([users[1]!.content, users[1]!.model_parts], ["> $lint?\nNo", [[2, 8]]]);
  } finally {
    await unmount();
  }
});

test("an edit with the picks of a late question keeps the places of both", async () => {
  const { agent, calls, act, unmount } = await mount();
  const states = { q1: { answers: [{ picks: [], other: "Hide it" }], step: 0 } };
  const asks = { ...lateQuestion, questions: [{ ...lateQuestion.questions[0]!, question: "Run $lint?" }] };
  try {
    await act(() => agent().send(written("⟦$deploy⟧ it")));
    await act(() => calls[0]!.handlers.onUserInputRequest!(asks));
    await act(() => {
      calls[0]!.handlers.onDone!(done);
      calls[0]!.close();
    });
    await act(() => void agent().editAndResend(0, withLatePicks(agent().lateInputs, states, written("⟦$deploy⟧ it now"), "Choose")));
    assert.equal(marked(calls[1]), "> ⟦Run $lint?⟧\nHide it\n\n⟦$deploy⟧ it now");
  } finally {
    await unmount();
  }
});

test("a failed answer brings no old card into the next queued turn", async () => {
  const { agent, calls, act, unmount } = await mount();
  const g = globalThis as {
    approvalCalls?: unknown[][];
    approvalOk?: boolean;
    approvalGate?: Promise<void>;
    inputOutcome?: string;
    inputGate?: Promise<void>;
  };
  g.approvalCalls = [];
  g.approvalOk = false;
  g.inputOutcome = "gone";
  let open!: () => void;
  const gate = new Promise<void>((resolve) => {
    open = resolve;
  });
  g.approvalGate = gate;
  g.inputGate = gate;
  const question = { requestId: "q1", questions: [{ id: "x", question: "Which?", options: [] }] };
  try {
    await act(() => agent().send("fix it"));
    const a = calls[0]!;
    await act(() => a.handlers.onPendingApproval!({ id: "a1", tool: "Bash", arguments: {}, kind: "command", title: "a1" }));
    await act(() => a.handlers.onUserInputRequest!(question));
    let answered!: Promise<unknown>;
    await act(() => {
      answered = Promise.all([agent().confirmApproval("a1", true), agent().answerInput("q1", { x: ["y"] })]);
    });
    await act(() => {
      a.handlers.onDone!(done);
      a.close();
    });
    await act(() => agent().send("next"));
    open();
    await React.act(async () => answered);
    assert.equal(agent().status, "streaming");
    assert.deepEqual(agent().pendingApprovals, []);
    assert.deepEqual(agent().pendingInputs, []);
    // The answer itself is not lost: it runs after the turn that took its place.
    await act(() => {
      calls[1]!.handlers.onDone!(done);
      calls[1]!.close();
    });
    assert.equal(marked(calls[2]), "> ⟦Which?⟧\ny");
  } finally {
    delete g.approvalCalls;
    delete g.approvalOk;
    delete g.approvalGate;
    delete g.inputOutcome;
    delete g.inputGate;
    await unmount();
  }
});

const lateQuestion = {
  requestId: "q1",
  questions: [{ id: "x", question: "Hide the header?", header: "", options: [], multiSelect: false }],
};

test("an answer after the time limit becomes the next message, once", async () => {
  const { agent, calls, act, unmount } = await mount();
  const g = globalThis as { inputOutcome?: string };
  g.inputOutcome = "gone";
  try {
    await act(() => agent().send("fix it"));
    const h = calls[0]!.handlers;
    await act(() => h.onUserInputRequest!(lateQuestion));
    // The CLI got no answer and goes on, but the card stays.
    await act(() => h.onUserInputResolved!("q1", true));
    assert.deepEqual(agent().pendingInputs, []);
    assert.deepEqual(agent().lateInputs, [lateQuestion]);
    await act(() => {
      h.onDone!(done);
      calls[0]!.close();
    });
    assert.deepEqual(agent().lateInputs, [lateQuestion]);
    await act(() => void agent().answerInput("q1", { x: ["Hide it"] }));
    await act(() => void agent().answerInput("q1", { x: ["Hide it"] }));
    assert.equal(calls.length, 2);
    assert.equal(marked(calls[1]), "> ⟦Hide the header?⟧\nHide it");
    assert.deepEqual(agent().lateInputs, []);
  } finally {
    delete g.inputOutcome;
    await unmount();
  }
});

test("an answer carries its files, and a late one says that they were not sent", async () => {
  for (const words of [["Hide it"], []]) {
    const { agent, calls, act, unmount } = await mount();
    const g = globalThis as { inputOutcome?: string; inputCalls?: unknown[][]; toastErrors?: string[] };
    g.inputOutcome = "gone";
    g.inputCalls = [];
    g.toastErrors = [];
    try {
      await act(() => agent().send("fix it"));
      const h = calls[0]!.handlers;
      await act(() => h.onUserInputRequest!(lateQuestion));
      await act(() => h.onUserInputResolved!("q1", true));
      await act(() => {
        h.onDone!(done);
        calls[0]!.close();
      });
      await act(() => void agent().answerInput("q1", { x: words }, { x: ["m1"] }));
      assert.deepEqual(g.inputCalls, [["q1", { x: words }, "local", { x: ["m1"] }]]);
      assert.deepEqual(g.toastErrors, ["agent.input.files_not_sent"]);
      // Files alone leave nothing to say in a message.
      assert.equal(calls.length, words.length ? 2 : 1);
    } finally {
      delete g.inputOutcome;
      delete g.inputCalls;
      delete g.toastErrors;
      await unmount();
    }
  }
});

test("a late answer while the turn goes on waits for its end", async () => {
  const { agent, calls, act, unmount } = await mount();
  const g = globalThis as { inputOutcome?: string };
  g.inputOutcome = "gone";
  try {
    await act(() => agent().send("fix it"));
    const h = calls[0]!.handlers;
    await act(() => h.onUserInputRequest!(lateQuestion));
    await act(() => h.onUserInputResolved!("q1", true));
    await act(() => void agent().answerInput("q1", { x: ["Hide it"] }));
    assert.equal(calls.length, 1, "the running turn is not replaced");
    await act(() => {
      h.onDone!(done);
      calls[0]!.close();
    });
    assert.equal(marked(calls[1]), "> ⟦Hide the header?⟧\nHide it");
  } finally {
    delete g.inputOutcome;
    await unmount();
  }
});

test("an answer the server no longer waits for, or that the CLI did not take, becomes the next message", async () => {
  for (const way of ["gone", "undelivered"]) {
    const { agent, calls, act, unmount } = await mount();
    const g = globalThis as { inputOutcome?: string };
    if (way === "gone") g.inputOutcome = "gone";
    try {
      await act(() => agent().send("fix it"));
      const h = calls[0]!.handlers;
      await act(() => h.onUserInputRequest!(lateQuestion));
      await act(() => void agent().answerInput("q1", { x: ["Hide it", { text: "Keep $deploy", modelParts: [[0, 12]] }] }));
      if (way === "undelivered") {
        // The server gives the answer back as text only.
        await act(() => h.onUserInputUndelivered!({ questions: lateQuestion.questions, answers: { x: ["Hide it", "Keep $deploy"] } }));
      }
      await act(() => {
        h.onDone!(done);
        calls[0]!.close();
      });
      assert.equal(marked(calls[1]), "> ⟦Hide the header?⟧\nHide it, ⟦Keep $deploy⟧", way);
    } finally {
      delete g.inputOutcome;
      await unmount();
    }
  }
});

test("an answer to an MCP server's form that did not go through shows an error, as no message can carry it", async () => {
  const form = { requestId: "q1", questions: [{ ...lateQuestion.questions[0]!, skippable: true }] };
  for (const way of ["gone", "undelivered"]) {
    const { agent, calls, act, unmount } = await mount();
    const g = globalThis as { inputOutcome?: string; toastErrors?: string[] };
    if (way === "gone") g.inputOutcome = "gone";
    g.toastErrors = [];
    try {
      await act(() => agent().send("fix it"));
      const h = calls[0]!.handlers;
      await act(() => h.onUserInputRequest!(form));
      await act(() => void agent().answerInput("q1", { x: ["Hide it"] }));
      if (way === "undelivered") {
        await act(() => h.onUserInputUndelivered!({ questions: form.questions, answers: { x: ["Hide it"] } }));
      }
      await act(() => {
        h.onDone!(done);
        calls[0]!.close();
      });
      assert.deepEqual(g.toastErrors, ["agent.input.submit_failed"], way);
      assert.equal(calls.length, 1, "no message goes out");
    } finally {
      delete g.inputOutcome;
      delete g.toastErrors;
      await unmount();
    }
  }
});

test("a slash command keeps the late questions for the next message", async () => {
  const { agent, calls, act, unmount } = await mount();
  try {
    await act(() => agent().send("fix it"));
    await act(() => calls[0]!.handlers.onUserInputRequest!(lateQuestion));
    for (const [turn, text] of ["/goal ship it", "go on"].entries()) {
      await act(() => {
        calls[turn]!.handlers.onDone!(done);
        calls[turn]!.close();
      });
      assert.deepEqual(agent().lateInputs, [lateQuestion], text);
      await act(() => agent().send(text));
      assert.equal(calls[turn + 1]!.req.user_message, text);
    }
    assert.deepEqual(agent().lateInputs, []);
  } finally {
    await unmount();
  }
});

// Each path that sends a user message, and each kind of message. The panel adds the picks with `withPicks`.
for (const path of ["send", "edit", "regenerate", "retry"] as const) {
  for (const [kind, text] of [
    ["message", "fix it"],
    ["path", "/Users/me/app"],
    ["command", "/goal ship it"],
    ["automatic turn", "[Automatic setup check] It failed."],
  ] as const) {
    test(`the picks of a late question arrive once: ${path}, ${kind}`, async () => {
      const { agent, calls, act, unmount } = await mount();
      const states = { q1: { answers: [{ picks: [], other: "Hide it" }], step: 0 } };
      const withPicks = (typed: string) => withLatePicks(agent().lateInputs, states, typed, "Choose");
      const end = () =>
        act(() => {
          calls.at(-1)!.handlers.onDone!(done);
          calls.at(-1)!.close();
        });
      try {
        await act(() => agent().send(text));
        await act(() => calls[0]!.handlers.onUserInputRequest!(lateQuestion));
        await end();
        assert.deepEqual(agent().lateInputs, [lateQuestion]);

        if (path === "send") await act(() => agent().send(withPicks(text)));
        else if (path === "retry") await act(() => agent().retry(false, withPicks));
        else await act(() => void agent().editAndResend(0, withPicks(path === "edit" ? `${text} now` : text)));
        const carried = kind === "message" || kind === "path";
        assert.equal(calls.length, 2);
        assert.ok((calls[1]!.req.user_message as string).includes(text));
        assert.deepEqual(agent().lateInputs, carried ? [] : [lateQuestion]);
        // The server finds the stored turn by its old text.
        if (path === "retry") assert.equal(calls[1]!.req.edit_user_text, carried ? text : undefined);
        await end();
        await act(() => agent().send(withPicks("go on")));

        const picks = "> ⟦Hide the header?⟧\nHide it\n\n";
        const sent = calls.slice(1).map(marked);
        assert.deepEqual(sent.map((message) => message.startsWith(picks)), [carried, !carried]);
        assert.deepEqual(agent().lateInputs, []);
      } finally {
        await unmount();
      }
    });
  }
}

test("a retry of a hidden request leaves the late question open", async () => {
  const { agent, calls, act, unmount } = await mount();
  try {
    await act(() => agent().send("hidden", undefined, { hidden: true }));
    await act(() => calls[0]!.handlers.onUserInputRequest!(lateQuestion));
    await act(() => {
      calls[0]!.handlers.onError!("boom");
      calls[0]!.close();
    });
    await act(() => agent().retry(false, (text: string) => `picks ${text}`));
    assert.equal(calls[1]!.req.user_message, "hidden");
    assert.deepEqual(agent().lateInputs, [lateQuestion]);
  } finally {
    await unmount();
  }
});

test("a failed answer after a Stop brings the question back instead of starting a turn", async () => {
  const { agent, calls, act, unmount } = await mount();
  const g = globalThis as { inputOutcome?: string; inputGate?: Promise<void> };
  g.inputOutcome = "failed";
  let open!: () => void;
  g.inputGate = new Promise((resolve) => {
    open = resolve;
  });
  try {
    await act(() => agent().send("fix it"));
    await act(() => calls[0]!.handlers.onUserInputRequest!(lateQuestion));
    let answered!: Promise<unknown>;
    await act(() => {
      answered = agent().answerInput("q1", { x: ["Hide it"] });
    });
    await act(() => agent().stop());
    open();
    await React.act(async () => answered);
    assert.equal(calls.length, 1);
    assert.deepEqual(agent().lateInputs, [lateQuestion]);
  } finally {
    delete g.inputOutcome;
    delete g.inputGate;
    await unmount();
  }
});

/** Answer the open question `q1`; `during` runs while the answer is on its way. */
async function answerDuring(
  { agent, act }: Awaited<ReturnType<typeof mount>>,
  outcome: string,
  during: () => Promise<unknown>,
) {
  const g = globalThis as { inputOutcome?: string; inputGate?: Promise<void> };
  g.inputOutcome = outcome;
  let open!: () => void;
  g.inputGate = new Promise((resolve) => {
    open = resolve;
  });
  try {
    let answered!: Promise<boolean>;
    await act(() => {
      answered = agent().answerInput("q1", { x: ["Hide it"] });
    });
    await during();
    open();
    let result!: boolean;
    await React.act(async () => {
      result = await answered;
    });
    return result;
  } finally {
    delete g.inputOutcome;
    delete g.inputGate;
  }
}

test("a question that waits as its turn ends stays on screen as a late one, an approval does not", async () => {
  const { agent, calls, act, unmount } = await mount();
  try {
    await act(() => agent().send("fix it"));
    const h = calls[0]!.handlers;
    await act(() => h.onUserInputRequest!(lateQuestion));
    await act(() => h.onPendingApproval!({ id: "a1", tool: "Bash", arguments: {}, kind: "command", title: "a1" }));
    await act(() => {
      h.onDone!(done);
      calls[0]!.close();
    });
    assert.deepEqual(agent().pendingInputs, []);
    assert.deepEqual(agent().lateInputs, [lateQuestion]);
    assert.deepEqual(agent().pendingApprovals, []);
    // An approval that is over starts nothing.
    await act(() => void agent().confirmApproval("a1", true));
    assert.equal(calls.length, 1);
    await act(() => agent().closeLateInputs());
    assert.deepEqual(agent().lateInputs, []);
  } finally {
    await unmount();
  }
});

test("a failed answer never shows as open again once the CLI stopped waiting", async () => {
  for (const way of ["expired", "done", "error"]) {
    const view = await mount();
    const { agent, calls, act, unmount } = view;
    try {
      await act(() => agent().send("fix it"));
      const h = calls[0]!.handlers;
      await act(() => h.onUserInputRequest!(lateQuestion));
      const sent = await answerDuring(view, "failed", () =>
        act(() => {
          if (way === "expired") return h.onUserInputResolved!("q1", true);
          if (way === "done") h.onDone!(done);
          else h.onError!("boom");
          calls[0]!.close();
        }),
      );
      assert.equal(sent, false, way);
      assert.deepEqual(agent().pendingInputs, [], way);
      assert.deepEqual(agent().lateInputs, [lateQuestion], way);
      // Nobody knows if the answer arrived, so no paid turn starts on its own.
      assert.equal(calls.length, 1, way);
    } finally {
      await unmount();
    }
  }
});

test("an answer that the CLI took is not sent again when its response got lost", async () => {
  const view = await mount();
  const { agent, calls, act, unmount } = view;
  try {
    await act(() => agent().send("fix it"));
    const h = calls[0]!.handlers;
    await act(() => h.onUserInputRequest!(lateQuestion));
    assert.equal(await answerDuring(view, "failed", () => act(() => h.onUserInputResolved!("q1", false))), true);
    assert.deepEqual([agent().pendingInputs, agent().lateInputs], [[], []]);
    await act(() => {
      h.onDone!(done);
      calls[0]!.close();
    });
    assert.equal(calls.length, 1);
  } finally {
    await unmount();
  }
});

test("a late answer asks the server first, and starts no turn when it arrived before or nobody knows", async () => {
  for (const [outcome, stays] of [["sent", false], ["failed", true]] as const) {
    const view = await mount();
    const { agent, calls, act, unmount } = view;
    const g = globalThis as { inputCalls?: unknown[][] };
    try {
      await act(() => agent().send("fix it"));
      const h = calls[0]!.handlers;
      await act(() => h.onUserInputRequest!(lateQuestion));
      await act(() => h.onUserInputResolved!("q1", true));
      await act(() => {
        h.onDone!(done);
        calls[0]!.close();
      });
      g.inputCalls = [];
      await answerDuring(view, outcome, async () => {});
      assert.deepEqual(g.inputCalls.map((args) => args[0]), ["q1"], outcome);
      assert.equal(calls.length, 1, outcome);
      assert.deepEqual(agent().lateInputs, stays ? [lateQuestion] : [], outcome);
    } finally {
      await unmount();
    }
  }
});

test("an answer sent as the user leaves the chat goes to the chat that asked", async () => {
  const { agent, calls, act, unmount } = await mount();
  const g = globalThis as { inputCalls?: unknown[][] };
  try {
    await act(() => agent().send("fix it"));
    const h = calls[0]!.handlers;
    await act(() => h.onConversationMeta!({ conversation_id: "c1", title: "one" }));
    await act(() => h.onUserInputRequest!(lateQuestion));
    await act(() => agent().openConversation("c2", []));
    g.inputCalls = [];
    let sent!: boolean;
    await React.act(async () => {
      sent = await agent().answerInput("q1", { x: ["Hide it"] });
    });
    assert.equal(sent, true);
    assert.deepEqual(g.inputCalls.map((args) => args.slice(0, 2)), [["q1", { x: ["Hide it"] }]]);
    await act(() => void agent().activateConversation("c1"));
    assert.deepEqual(agent().pendingInputs, []);
  } finally {
    await unmount();
  }
});

test("a question outlives a lost stream, and the user's own next message closes it", async () => {
  const { agent, calls, act, unmount } = await mount();
  try {
    await act(() => agent().send("fix it"));
    await act(() => calls[0]!.handlers.onUserInputRequest!(lateQuestion));
    await act(() => {
      calls[0]!.handlers.onError!("boom");
      calls[0]!.close();
    });
    assert.deepEqual(agent().pendingInputs, []);
    assert.deepEqual(agent().lateInputs, [lateQuestion]);
    await act(() => agent().send("hidden", undefined, { hidden: true }));
    assert.deepEqual(agent().lateInputs, [lateQuestion]);
    await act(() => agent().send("never mind"));
    assert.deepEqual(agent().lateInputs, []);
  } finally {
    await unmount();
  }
});

test("only a confirmed stop marks a subagent row stopped, before or after its row ends", async () => {
  const { agent, calls, act, unmount } = await mount();
  const g = globalThis as { subagentStopOutcome?: string; subagentGate?: Promise<void> };
  const row = (id: string) => agent().messages.at(-1)?.toolCalls?.find((c) => c.id === id);
  try {
    await act(() => agent().send("fix it"));
    const h = calls[0]!.handlers;
    for (const id of ["s1", "s2", "s3"]) {
      const start = { id, tool: "Task", reason: "", arguments: {}, kind: "subagent", stoppable: true };
      await act(() => h.onToolStart!(start));
    }
    // Confirmed while the row runs: the CLI then ends it as failed, and the row says stopped.
    await act(() => void agent().stopSubagent("s1"));
    await act(() => h.onToolEnd!({ id: "s1", tool: "Task", status: "error", result: "aborted" }));
    assert.equal(row("s1")?.status, "done");
    assert.equal(row("s1")?.payload?.stopped, true);
    // The subagent ended before the stop reached it: the row keeps its own status.
    g.subagentStopOutcome = "ended";
    await act(() => void agent().stopSubagent("s2"));
    await act(() => h.onToolEnd!({ id: "s2", tool: "Task", status: "error", result: "boom" }));
    assert.equal(row("s2")?.status, "error");
    assert.equal(row("s2")?.payload?.stopped, undefined);
    // The CLI ends the row while the stop is on its way, then confirms the stop.
    g.subagentStopOutcome = "cancelled";
    let open!: () => void;
    g.subagentGate = new Promise((resolve) => {
      open = resolve;
    });
    let stopping!: Promise<void>;
    await act(() => {
      stopping = agent().stopSubagent("s3");
    });
    await act(() => h.onToolEnd!({ id: "s3", tool: "Task", status: "error", result: "aborted" }));
    assert.equal(row("s3")?.status, "error");
    open();
    await React.act(async () => stopping);
    assert.equal(row("s3")?.status, "done");
    assert.equal(row("s3")?.payload?.stopped, true);
    assert.equal(row("s3")?.payload?.result, "aborted");
    assert.equal(h.signal.aborted, false, "the turn goes on");
  } finally {
    delete g.subagentStopOutcome;
    delete g.subagentGate;
    await unmount();
  }
});

test("a failed subagent stop does not stop the next turn when its own turn ended meanwhile", async () => {
  const { agent, calls, act, unmount } = await mount();
  const g = globalThis as { subagentStopOutcome?: string; subagentGate?: Promise<void> };
  g.subagentStopOutcome = "failed";
  let open!: () => void;
  g.subagentGate = new Promise((resolve) => {
    open = resolve;
  });
  try {
    await act(() => agent().send("fix it"));
    const a = calls[0]!;
    await act(() => a.handlers.onToolStart!({ id: "s1", tool: "Task", arguments: {}, kind: "subagent" }));
    let stopped!: Promise<void>;
    await act(() => {
      stopped = agent().stopSubagent("s1");
    });
    await act(() => {
      a.handlers.onDone!(done);
      a.close();
    });
    await act(() => agent().send("next"));
    const b = calls[1]!.handlers;
    open();
    await React.act(async () => stopped);
    assert.equal(b.signal.aborted, false);
  } finally {
    delete g.subagentStopOutcome;
    delete g.subagentGate;
    await unmount();
  }
});

test("a turn tells the Mac app once, when its chat id is known", async () => {
  const { agent, calls, act, unmount } = await mount();
  const started: string[] = [];
  const turnStarted = async (chat: string) => {
    started.push(chat);
    throw new Error("no handler");
  };
  Object.assign(window, { skynetDesktop: { computer: { turnStarted } } });
  try {
    await act(() => agent().send("one"));
    assert.deepEqual(started, []);
    await act(() => calls[0]!.handlers.onConversationMeta!({ conversation_id: "c1", title: "one" }));
    assert.deepEqual(started, ["c1"]);
  } finally {
    await unmount();
  }
});

/** The panel's own ``reloadShownChat`` body, run without mounting the panel. */
function panelReload(): (context: Record<string, unknown>) => (id: string) => Promise<void> {
  const text = readFileSync(new URL("../components/GeneralistPanel.tsx", import.meta.url), "utf8");
  const tree = ts.createSourceFile("panel.tsx", text, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  let body = "";
  const visit = (node: ts.Node) => {
    if (ts.isVariableDeclaration(node) && node.name.getText(tree) === "reloadShownChat") {
      body = (node.initializer as ts.CallExpression).arguments[0]!.getText(tree);
    }
    ts.forEachChild(node, visit);
  };
  visit(tree);
  assert.ok(body);
  const code = ts.transpileModule(`(${body})`, { compilerOptions: { target: ts.ScriptTarget.ES2022 } }).outputText;
  return (context) => new Function(...Object.keys(context), `return ${code}`)(...Object.values(context));
}

/** The panel's own error banner element, with the real banner and countdown button. */
async function panelBanner(): Promise<(agent: Agent) => React.ReactNode> {
  const text = readFileSync(new URL("../components/GeneralistPanel.tsx", import.meta.url), "utf8");
  const tree = ts.createSourceFile("panel.tsx", text, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  let banner = "";
  const visit = (node: ts.Node) => {
    if (ts.isJsxSelfClosingElement(node) && node.tagName.getText(tree) === "ChatErrorBanner") banner = node.getText(tree);
    ts.forEachChild(node, visit);
  };
  visit(tree);
  assert.ok(banner);
  const code = ts.transpileModule(`(${banner})`, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.React },
    fileName: "banner.tsx",
  }).outputText;
  const { ChatErrorBanner } = await import("@/shared/ui/agent/chat-error-banner");
  const { CAPACITY_ERROR_CODE, capacityRetryDelay } = await import("@/shared/ui/agent/capacity-retry");
  const context = {
    React,
    ChatErrorBanner,
    CAPACITY_ERROR_CODE,
    capacityRetryDelay,
    msg: (key: string) => key,
    I18N_KEY: { BILLING_INSUFFICIENT_FUNDS: "funds" },
    errorIsNew: true,
    maySend: true,
  };
  const render = new Function(...Object.keys(context), "agent", "retryWithPicks", `return ${code}`);
  return (agent) =>
    agent.error
      ? render(...Object.values(context), agent, (automatic: boolean) => agent.retry(automatic, (message) => message))
      : null;
}

/** The server's saved time ``n``. */
const time = (n: number) => new Date(Date.UTC(2026, 0, 1, 0, 0, n)).toISOString();

for (const end of ["error", "stop"] as const) {
  const reply = end === "error" ? "waits behind the error" : "still shows";
  test(`a pin of the open chat after a turn ends by ${end} keeps its session, and a server reply ${reply}`, async () => {
    const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
    Object.assign(globalThis, { window: dom.window, document: dom.window.document, IS_REACT_ACT_ENVIRONMENT: true });
    const calls: Call[] = [];
    Object.assign(globalThis, { agentTestCalls: calls });
    const idle = new Set<string>();
    const reloadWith = panelReload();
    const missed: string[] = [];
    let saved: Agent["messages"] = [];
    let reads = 0;
    let agent!: Agent;
    function Probe({ at }: { at: string }) {
      agent = useGeneralistAgent({ wizardState: {} as never, trustMode: "supervised" });
      const { conversationId: id, status, messages, reloadConversation, openConversation } = agent;
      const busy = status === "streaming" || status === "queued";
      const reload = reloadWith({
        reloadLiveChat: reloadConversation,
        openShownChat: openConversation,
        liveChatRef: { current: { id, messages, busy } },
        getConversation: async () => (reads++, { messages: saved, updatedAt: at }),
        hideKickoffs: (m: unknown) => m,
        noteMissedReply: (chat: string) => missed.push(chat),
      });
      const rows = React.useMemo(() => [{ id: "c1", updatedAt: at }], [at]);
      useReloadOnServerTurn(id, busy, idle, rows, agent.savedAt, reload);
      return null;
    }
    const root = createRoot(document.getElementById("root")!);
    const savedAt = (n: number) => React.act(async () => root.render(React.createElement(Probe, { at: time(n) })));
    const session = () => ({
      key: agent.sessionKey,
      error: agent.error,
      goal: agent.goal?.objective,
      queued: agent.midTurn.queued.map((q) => q.text),
      paused: agent.midTurn.paused,
      usage: agent.contextUsage,
    });
    try {
      await savedAt(1);
      await React.act(async () => agent.send("one"));
      const h = calls[0]!.handlers;
      await React.act(async () => {
        h.onConversationMeta!({ conversation_id: "c1", title: "one", updated_from: null, updated_at: time(1) });
        h.onGoalUpdate!({ objective: "Ship it", status: "active" });
        h.onContextUsage!({ used_tokens: 10, max_tokens: 100 });
      });
      await React.act(async () => agent.midTurn.queue("later"));
      await React.act(async () => (end === "error" ? h.onError!("model failed") : agent.stop()));
      // The server saves what the ended turn wrote.
      await savedAt(2);
      const before = session();
      assert.equal(Boolean(before.error), end === "error");
      assert.equal(before.goal, "Ship it");
      assert.deepEqual(before.queued, ["later"]);
      assert.ok(before.usage);

      // A pin moves the saved time and adds no message.
      saved = [{ role: "user", content: "one" }];
      await savedAt(3);
      assert.deepEqual(session(), before);

      saved = [...saved, { role: "assistant", content: "server reply" }];
      await savedAt(4);
      assert.deepEqual(session(), before);
      if (end === "stop") {
        assert.equal(reads, 3);
        assert.equal(agent.messages.at(-1)?.content, "server reply");
      } else {
        // The error and its Retry stay on view, so the panel notes the chat for a later read.
        assert.deepEqual(missed, ["c1", "c1", "c1"]);
      }
    } finally {
      await React.act(async () => root.unmount());
    }
  });
}

test("a turn's plan is a proposal only when that turn was sent in plan mode", async () => {
  const { agent, calls, act, unmount } = await mount();
  Object.assign(globalThis, { cliCaps: new Set(["plan_mode"]), cliModel: "cli" });
  try {
    await act(() => agent().setInteractionMode("plan"));
    await act(() => agent().send("plan it"));
    await React.act(async () => {
      while (calls.length < 1) await new Promise((r) => setTimeout(r, 0));
    });
    assert.equal(calls[0]!.req.interaction_mode, "plan");
    // The user leaves plan mode while the turn still runs.
    await act(() => agent().setInteractionMode("default"));
    await act(() => calls[0]!.handlers.onPlan!("1. Fix it"));
    assert.equal(agent().messages.at(-1)?.proposedPlan, true);
    await act(() => {
      calls[0]!.handlers.onDone!(done);
      calls[0]!.close();
    });

    await act(() => agent().send("just do it"));
    await React.act(async () => {
      while (calls.length < 2) await new Promise((r) => setTimeout(r, 0));
    });
    assert.equal(calls[1]!.req.interaction_mode, undefined);
    await act(() => agent().setInteractionMode("plan"));
    await act(() => calls[1]!.handlers.onPlan!("1. Fix it"));
    assert.equal(agent().messages.at(-1)?.proposedPlan, undefined);

    // Plan mode belongs to its chat, so a new chat starts without it.
    assert.equal(agent().interactionMode, "plan");
    await act(() => agent().newSession());
    assert.equal(agent().interactionMode, "default");
  } finally {
    Object.assign(globalThis, { cliCaps: undefined, cliModel: undefined });
    await unmount();
  }
});

/** A chat on a CLI with plan mode; `turn(n)` waits for the n-th request and gives it with its mode. */
async function withPlanMode(run: (chat: Awaited<ReturnType<typeof mount>> & {
  turn: (n: number) => Promise<{ mode: string | undefined; end: () => Promise<void>; fail: (code: string) => Promise<void> }>;
}) => Promise<void>) {
  const chat = await mount();
  const { calls, act, unmount } = chat;
  Object.assign(globalThis, { cliCaps: new Set(["plan_mode"]), cliModel: "cli" });
  const turn = async (n: number) => {
    await React.act(async () => {
      for (let i = 0; calls.length < n && i < 200; i++) await new Promise((r) => setTimeout(r, 0));
    });
    const call = calls[n - 1];
    assert.ok(call, `request ${n} was sent`);
    return {
      mode: call.req.interaction_mode as string | undefined,
      end: () => act(() => {
        call.handlers.onDone!(done);
        call.close();
      }),
      fail: (code: string) => act(() => {
        call.handlers.onError!("It failed.", code);
        call.close();
      }),
    };
  };
  try {
    await run({ ...chat, turn });
  } finally {
    Object.assign(globalThis, { cliCaps: undefined, cliModel: undefined });
    await unmount();
  }
}

for (const [written, later] of [["plan", "default"], ["default", "plan"]] as const) {
  test(`a message queued in ${written} mode goes in it after the chat changes to ${later} mode`, () =>
    withPlanMode(async ({ agent, act, turn }) => {
      await act(() => agent().send("first"));
      const first = await turn(1);
      await act(() => agent().setInteractionMode(written));
      await act(() => agent().midTurn.queue("second"));
      await act(() => agent().setInteractionMode(later));
      await first.end();
      const second = await turn(2);
      assert.equal(second.mode, written === "plan" ? "plan" : undefined);
      // The chip shows the mode of the next message that the user writes.
      assert.equal(agent().interactionMode, later);
      await second.end();
      await act(() => agent().send("third"));
      assert.equal((await turn(3)).mode, later === "plan" ? "plan" : undefined);
    }));
}

for (const automatic of [false, true]) {
  test(`${automatic ? "the automatic" : "a"} retry of a failed plan message stays in plan mode`, () =>
    withPlanMode(async ({ agent, act, turn }) => {
      await act(() => agent().setInteractionMode("plan"));
      await act(() => agent().send("plan it"));
      await act(() => agent().setInteractionMode("default"));
      await (await turn(1)).fail("agent.failed");
      await act(() => agent().retry(automatic));
      const again = await turn(2);
      assert.equal(again.mode, "plan");
      await again.end();
      // A new reply to a message that worked is a new choice, so the chip decides.
      await act(() => agent().retry());
      assert.equal((await turn(3)).mode, undefined);
    }));
}

test("messages that a scheduled run refused keep the mode they were written in", () =>
  withPlanMode(async ({ agent, act, turn }) => {
    await act(() => agent().send("change it"));
    await (await turn(1)).fail("agent.schedule.running");
    await act(() => agent().setInteractionMode("plan"));
    await act(() => agent().send("plan it"));
    await act(() => agent().setInteractionMode("default"));
    // The refused message goes first, and the new one waits behind it.
    const refused = await turn(2);
    assert.equal(refused.mode, undefined);
    await refused.end();
    const plan = await turn(3);
    assert.equal(plan.mode, "plan");
    await plan.fail("agent.schedule.running");
    await act(() => agent().retry());
    assert.equal((await turn(4)).mode, "plan");
  }));

test("a refused plan message stays a plan when the user edits it, or edits an older message", () =>
  withPlanMode(async ({ agent, act, turn }) => {
    Object.assign(globalThis, { cliCaps: new Set(["plan_mode", "rollback"]) });
    await act(() => agent().send("older"));
    await (await turn(1)).end();
    await act(() => agent().setInteractionMode("plan"));
    await act(() => agent().send("plan it"));
    await act(() => agent().setInteractionMode("default"));
    await (await turn(2)).fail("agent.schedule.running");
    await act(() => agent().editAndResend(agent().messages.length - 1, "plan it well"));
    const edited = await turn(3);
    assert.equal(edited.mode, "plan");
    await edited.fail("agent.schedule.running");
    await act(() => agent().editAndResend(0, "older, edited"));
    const older = await turn(4);
    assert.equal(older.mode, undefined);
    await older.end();
    const refused = await turn(5);
    assert.equal(refused.mode, "plan");
  }));

for (const mode of ["default", "plan"] as const) {
  test(`a plan message written during a ${mode} turn ${mode === "plan" ? "joins it" : "waits for its own turn"}`, () =>
    withPlanMode(async ({ agent, act, turn }) => {
      const steers: unknown[] = [];
      Object.assign(globalThis, { steers });
      await act(() => agent().setInteractionMode(mode));
      await act(() => agent().send("first"));
      await turn(1);
      await act(() => agent().setInteractionMode("plan"));
      await act(() => agent().midTurn.steer("plan it"));
      await settle();
      assert.equal(steers.length, mode === "plan" ? 1 : 0);
      if (mode === "default") assert.deepEqual(agent().midTurn.queued.map((item) => item.mode), ["plan"]);
    }));
}

test("a chat of the web account has no plan mode, whatever CLI the composer last knew", () =>
  withPlanMode(async ({ agent, act, turn }) => {
    await act(() => agent().setInteractionMode("plan"));
    Object.assign(globalThis, { onWeb: true, cliModel: null });
    try {
      await act(() => agent().send("change it"));
      assert.equal((await turn(1)).mode, undefined);
    } finally {
      Object.assign(globalThis, { onWeb: undefined });
    }
  }));

/** The chat's model from now on is a CLI whose features do not include plan mode. */
const loseThePlanMode = () => Object.assign(globalThis, { cliCaps: new Set(["fork", "rollback"]) });

/** Gives a request that must not go out the time to go out. */
const settle = () => React.act(async () => {
  for (let i = 0; i < 20; i++) await new Promise((r) => setTimeout(r, 0));
});

test("a queued plan message waits when the model has no plan mode, and the user can send any item", () =>
  withPlanMode(async ({ agent, act, turn, calls }) => {
    const queued = () => agent().midTurn.queued.map((item) => item.text);
    await act(() => agent().send("first"));
    const first = await turn(1);
    await act(() => agent().setInteractionMode("plan"));
    await act(() => agent().midTurn.queue("plan it"));
    await act(() => agent().setInteractionMode("default"));
    await act(() => agent().midTurn.queue("change it"));
    loseThePlanMode();
    await first.end();
    await settle();
    assert.equal(calls.length, 1);
    assert.deepEqual(queued(), ["plan it", "change it"]);
    assert.equal(agent().midTurn.paused, true);
    // The tray did not show the notice yet, so this click is no choice to go without plan mode.
    await act(() => agent().midTurn.promote(agent().midTurn.queued[0]!.id));
    await settle();
    assert.equal(calls.length, 1);
    assert.deepEqual(queued(), ["plan it", "change it"]);
    await act(() => agent().midTurn.promote(agent().midTurn.queued[1]!.id, true));
    const change = await turn(2);
    assert.equal(calls[1]!.req.user_message, "change it");
    await change.end();
    await settle();
    assert.equal(calls.length, 2);
    assert.deepEqual(queued(), ["plan it"]);
    await act(() => agent().midTurn.promote(agent().midTurn.queued[0]!.id, true));
    assert.equal((await turn(3)).mode, undefined);
  }));

for (const automatic of [false, true]) {
  test(`${automatic ? "an automatic" : "a"} retry sends no plan message to a model with no plan mode`, () =>
    withPlanMode(async ({ agent, act, turn, calls }) => {
      const errors: string[] = [];
      Object.assign(globalThis, { toastErrors: errors });
      await act(() => agent().setInteractionMode("plan"));
      await act(() => agent().send("plan it"));
      await (await turn(1)).fail("agent.failed");
      loseThePlanMode();
      await act(() => agent().retry(automatic));
      await settle();
      assert.equal(calls.length, 1);
      assert.deepEqual(errors, ["agent.cli.no_plan_mode"]);
      assert.equal(agent().messages[0]?.content, "plan it");
      // An edit is the user's choice to send it to this model.
      await act(() => agent().editAndResend(0, "do it"));
      assert.equal((await turn(2)).mode, undefined);
    }));
}

test("a new reply to a plan message that worked goes as a normal turn to a model with no plan mode", () =>
  withPlanMode(async ({ agent, act, turn }) => {
    const errors: string[] = [];
    Object.assign(globalThis, { toastErrors: errors });
    await act(() => agent().setInteractionMode("plan"));
    await act(() => agent().send("plan it"));
    await (await turn(1)).end();
    loseThePlanMode();
    await act(() => agent().retry());
    assert.equal((await turn(2)).mode, undefined);
    assert.deepEqual(errors, []);
  }));

for (const next of ["retry", "send"] as const) {
  test(`a refused plan message waits in the queue on a ${next} when the model has no plan mode`, () =>
    withPlanMode(async ({ agent, act, turn, calls }) => {
      await act(() => agent().setInteractionMode("plan"));
      await act(() => agent().send("plan it"));
      await (await turn(1)).fail("agent.schedule.running");
      loseThePlanMode();
      await act(() => (next === "retry" ? agent().retry() : agent().send("change it")));
      await settle();
      assert.equal(calls.length, 1);
      const { queued } = agent().midTurn;
      assert.deepEqual(
        queued.map((item) => [item.text, item.mode === "plan"]),
        [["plan it", true], ...(next === "send" ? [["change it", false]] : [])],
      );
      assert.equal(agent().messages.length, 0);
      assert.equal(agent().error, null);
      await act(() => agent().midTurn.promote(queued.at(-1)!.id, true));
      assert.equal((await turn(2)).mode, undefined);
    }));
}

// The tray does not show a hidden message, so the user could not free a queue that waits for one.
for (const place of ["refused", "queued"] as const) {
  test(`a hidden plan message that was ${place} fails in the open when the model has no plan mode`, () =>
    withPlanMode(async ({ agent, act, turn, calls }) => {
      await act(() => agent().setInteractionMode("plan"));
      await act(() => agent().send(place === "refused" ? "back" : "plan it", undefined, { hidden: place === "refused" }));
      await (await turn(1)).fail("agent.schedule.running");
      if (place === "refused") {
        loseThePlanMode();
        await act(() => agent().send("change it"));
      } else {
        await act(() => agent().send("back", undefined, { hidden: true }));
        const plan = await turn(2);
        await act(() => agent().midTurn.queue("change it"));
        loseThePlanMode();
        await plan.end();
      }
      await settle();
      const sent = calls.length;
      assert.equal(agent().error, "agent.cli.no_plan_mode");
      // Each message that still waits is in the tray, and one click sends it.
      assert.deepEqual(agent().midTurn.queued.map((item) => item.text), ["change it"]);
      await act(() => agent().midTurn.promote(agent().midTurn.queued[0]!.id, true));
      await turn(sent + 1);
      assert.equal(calls[sent]!.req.user_message, "change it");
      assert.deepEqual(agent().midTurn.queued, []);
    }));
}

test("a plan message goes out while the features of the CLI load, and the server's refusal ends plan mode", () =>
  withPlanMode(async ({ agent, act, turn }) => {
    await act(() => agent().send("first"));
    const first = await turn(1);
    await act(() => agent().setInteractionMode("plan"));
    await act(() => agent().midTurn.queue("plan it"));
    Object.assign(globalThis, { cliCaps: null, cliModel: "muse/spark", cliTurnModel: "muse/spark" });
    try {
      await first.end();
      const plan = await turn(2);
      assert.equal(plan.mode, "plan");
      await plan.fail("agent.cli.no_plan_mode");
      assert.equal(agent().error, "agent.cli.no_plan_mode");
      assert.equal(agent().interactionMode, "default");
    } finally {
      Object.assign(globalThis, { cliTurnModel: undefined });
    }
  }));

for (const answer of ["muse/spark", "managed", null]) {
  test(`a plan message is not sent when its turn's model turns out to be ${answer}`, () =>
    withPlanMode(async ({ agent, act, calls }) => {
      await act(() => agent().setInteractionMode("plan"));
      Object.assign(globalThis, {
        cliCaps: null,
        modelAnswer: async () => {
          if (answer?.includes("/")) loseThePlanMode();
          return answer;
        },
      });
      try {
        await act(() => agent().send("plan it"));
        await settle();
        assert.equal(calls.length, 0);
        assert.equal(agent().error, "agent.cli.no_plan_mode");
        assert.equal(agent().messages[0]?.content, "plan it");
      } finally {
        Object.assign(globalThis, { modelAnswer: undefined });
      }
    }));
}

test("a plan message taken back from the queue turns plan mode on again", () =>
  withPlanMode(async ({ agent, act, turn }) => {
    await act(() => agent().send("first"));
    await turn(1);
    for (const back of ["edit", "recall"]) {
      await act(() => agent().setInteractionMode("plan"));
      await act(() => agent().midTurn.queue("plan it"));
      await act(() => agent().setInteractionMode("default"));
      const id = agent().midTurn.queued[0]!.id;
      await act(async () => void (back === "edit" ? await agent().midTurn.edit(id) : agent().midTurn.recallLast()));
      assert.equal(agent().interactionMode, "plan", back);
      assert.equal(agent().midTurn.queued.length, 0);
    }
  }));

test("a chat that moves to a new id keeps its mode and the mode of each queued message", () =>
  withPlanMode(async ({ agent, act, turn }) => {
    await act(() => agent().send("first"));
    const first = await turn(1);
    await act(() => agent().midTurn.queue("change it"));
    await act(() => agent().setInteractionMode("plan"));
    await first.fail("agent.failed");
    await act(() => agent().openConversation(null, [], { moveQueue: true }));
    assert.equal(agent().interactionMode, "plan");
    await act(() => agent().midTurn.promote(agent().midTurn.queued[0]!.id));
    assert.equal((await turn(2)).mode, undefined);
  }));

test("a turn sends plan mode only to a CLI that declares it", () => {
  assert.deepEqual(cliTurnOptions(null, "plan"), {});
  Object.assign(globalThis, { cliCaps: new Set(["fork"]) });
  try {
    assert.deepEqual(cliTurnOptions("cli", "plan"), {});
    Object.assign(globalThis, { cliCaps: new Set(["rollback", "plan_mode"]) });
    assert.deepEqual(cliTurnOptions("cli", "default"), {});
    assert.deepEqual(cliTurnOptions("cli", "plan"), { interaction_mode: "plan" });
  } finally {
    Object.assign(globalThis, { cliCaps: undefined });
  }
});

test("a live turn's plan is no proposal and the turn sends no plan mode", async () => {
  const { agent, calls, act, unmount } = await mount();
  Object.assign(globalThis, { cliCaps: new Set(["plan_mode"]), cliModel: "cli" });
  try {
    await act(() => agent().send("plan it"));
    await React.act(async () => {
      while (calls.length < 1) await new Promise((r) => setTimeout(r, 0));
    });
    assert.equal(calls[0]!.req.interaction_mode, undefined);
    await act(() => calls[0]!.handlers.onPlan!("1. Fix it"));
    assert.equal(agent().messages.at(-1)?.plan, "1. Fix it");
    assert.equal(agent().messages.at(-1)?.proposedPlan, undefined);
  } finally {
    Object.assign(globalThis, { cliCaps: undefined, cliModel: undefined });
    await unmount();
  }
});

test("a picked CLI account goes with a send in the same tick, and only for its own CLI", async () => {
  const { agent, calls, act, unmount } = await mount();
  Object.assign(globalThis, { cliCaps: new Set(), cliModel: "claude-code/opus" });
  const sent = (n: number) =>
    React.act(async () => {
      while (calls.length < n) await new Promise((r) => setTimeout(r, 0));
    });
  try {
    await act(() => agent().send("one"));
    await sent(1);
    assert.equal(calls[0]!.req.cli_account, undefined);
    await act(() => calls[0]!.handlers.onDone!(done));
    await act(() => {
      agent().setCliAccount("claude-code", "work");
      agent().send("two");
    });
    await sent(2);
    assert.equal(calls[1]!.req.cli_account, "work");
    await act(() => calls[1]!.handlers.onDone!(done));
    Object.assign(globalThis, { cliModel: "codex-cli/gpt" });
    await act(() => agent().send("three"));
    await sent(3);
    assert.equal(calls[2]!.req.cli_account, undefined);
    // A tagged Claude model runs as a subagent, on the account that the user picked for Claude.
    assert.deepEqual(calls[2]!.req.subagent_accounts, { "claude-code": "work" });
  } finally {
    Object.assign(globalThis, { cliCaps: undefined, cliModel: undefined });
    await unmount();
  }
});

/** Put a fake computer-use bridge on the window and list what the chat tells it. */
function fakeComputer(started: string[] = [], ran: unknown[] = []): string[] {
  const told: string[] = [];
  Object.assign(window, {
    skynetDesktop: {
      computer: {
        turnEnded: async (chat: string, serverRan?: boolean) => {
          ran.push(serverRan);
          return told.push(`turn ${chat}`);
        },
        chatEnded: async (chat: string) => told.push(`chat ${chat}`),
        turnStarted: async (chat: string) => started.push(chat),
      },
    },
  });
  return told;
}

test("each end of a turn tells the desktop app, before the next turn starts", async () => {
  const { agent, calls, act, unmount } = await mount();
  const told = fakeComputer();
  try {
    await act(() => agent().send("one"));
    await act(() => calls[0]!.handlers.onConversationMeta!({ conversation_id: "c1", title: "one" }));
    assert.deepEqual(told, []);
    await act(() => calls[0]!.handlers.onDone!(done));
    assert.deepEqual(told, ["turn c1"]);

    await act(() => agent().send("two"));
    assert.deepEqual(told, ["turn c1"]);
    await act(() => calls[1]!.handlers.onError!("socket closed"));
    assert.deepEqual(told, ["turn c1", "turn c1"]);

    await act(() => agent().send("three"));
    await act(() => agent().stop());
    assert.deepEqual(told, ["turn c1", "turn c1", "turn c1"]);
  } finally {
    await unmount();
  }
});

test("the end of a turn that the server never started keeps a stop of the agent browser", async () => {
  const { agent, calls, act, unmount } = await mount();
  const ran: unknown[] = [];
  fakeComputer([], ran);
  const meta = (i: number) =>
    act(() => calls[i]!.handlers.onConversationMeta!({ conversation_id: "c1", title: "one" }));
  try {
    await act(() => agent().send("one"));
    await meta(0);
    await act(() => calls[0]!.handlers.onDone!(done));
    await act(() => agent().send("two"));
    await act(() => calls[1]!.handlers.onError!("socket closed"));
    await act(() => agent().send("three"));
    await act(() => agent().stop());
    await act(() => agent().send("four"));
    await meta(3);
    await act(() => agent().stop());
    assert.deepEqual(ran, [true, false, false, true]);
  } finally {
    await unmount();
  }
});

test("a sent turn tells the desktop app when the server starts it, not when it still waits", async () => {
  const { agent, calls, act, unmount } = await mount();
  const started: string[] = [];
  const told = fakeComputer(started);
  try {
    for (const [i, message] of ["one", "two"].entries()) {
      await act(() => agent().send(message));
      assert.equal(started.length, i);
      await act(() => calls[i]!.handlers.onConversationMeta!({ conversation_id: "c1", title: "one" }));
      assert.deepEqual(started, Array(i + 1).fill("c1"));
      assert.equal(told.length, i);
      await act(() => calls[i]!.handlers.onDone!(done));
    }
  } finally {
    await unmount();
  }
});

test("a chat that closes, is discarded or unmounts ends its computer access once", async () => {
  const { agent, calls, act, unmount } = await mount();
  const told = fakeComputer();
  const closed = () => told.filter((line) => line.startsWith("chat "));
  try {
    await act(() => agent().openConversation("c1", []));
    // The same chat again is still open.
    await act(() => agent().openConversation("c1", []));
    assert.deepEqual(closed(), []);
    await act(() => agent().openConversation("c2", []));
    assert.deepEqual(closed(), ["chat c1"]);

    // A chat that streams stays open in the background.
    await act(() => agent().send("work"));
    await act(() => agent().openConversation("c3", []));
    assert.equal(calls[0]!.handlers.signal.aborted, false);
    assert.deepEqual(closed(), ["chat c1"]);
    await act(() => agent().discardConversation("c2"));
    assert.deepEqual(closed(), ["chat c1", "chat c2"]);
  } finally {
    await unmount();
  }
  assert.deepEqual(closed(), ["chat c1", "chat c2", "chat c3"]);
});

test("a chat that another window takes leaves this one, and its turn goes on", async () => {
  const { agent, calls, act, unmount } = await mount();
  const told = fakeComputer();
  try {
    await act(() => agent().send("work"));
    await act(() => calls[0]!.handlers.onConversationMeta!({ conversation_id: "c1", title: "t" }));
    told.length = 0;
    await act(() => agent().leaveConversation("c1"));
    assert.equal(calls[0]!.handlers.signal.aborted, true);
    assert.equal(calls[0]!.handlers.signal.reason?.name, "AbortError");
    // No stop, no end of the computer turn, no close of the chat.
    assert.deepEqual(told, []);
    assert.equal(agent().conversationId, null);
    assert.deepEqual(agent().messages, []);
    assert.equal(agent().status, "idle");
    assert.equal(agent().activateConversation("c1"), false);

    await act(() => agent().openConversation("c2", []));
    await act(() => agent().send("not sent yet"));
    await act(() => agent().leaveConversation("c2"));
    assert.equal(calls[1]!.handlers.signal.aborted, false);
    assert.equal(agent().conversationId, "c2");
  } finally {
    await unmount();
  }
});

test("the end of background work of an earlier turn reaches its call", async () => {
  const { agent, calls, act, unmount } = await mount();
  try {
    await act(() => agent().send("one"));
    await act(() => {
      calls[0]!.handlers.onToolStart!({ id: "bg", tool: "Agent", arguments: {} });
      calls[0]!.handlers.onToolEnd!({ id: "bg", tool: "Agent", status: "ok", result: "launched" });
      calls[0]!.handlers.onDone!(done);
      calls[0]!.close();
    });
    await act(() => agent().send("two"));
    await act(() => calls[1]!.handlers.onBackgroundEnd!({ id: "bg", backgroundEnd: "completed", backgroundEndedAt: 7 }));
    const payload = agent().messages[1]?.toolCalls?.[0]?.payload;
    assert.equal(payload?.backgroundEnd, "completed");
    assert.equal(payload?.backgroundEndedAt, 7);
    assert.equal(payload?.result, "launched", "the rest of the call stays");
  } finally {
    await unmount();
  }
});

test("a subagent that waits for memory shows it on its call until it starts", async () => {
  const { agent, calls, act, unmount } = await mount();
  try {
    await act(() => agent().send("one"));
    const waiting = () => agent().messages[1]?.toolCalls?.[0]?.payload?.waiting;
    await act(() => {
      calls[0]!.handlers.onToolStart!({ id: "s", tool: "subagent", arguments: {} });
      calls[0]!.handlers.onSubagentWaiting!({ id: "s", waiting: true });
    });
    assert.equal(waiting(), true);
    await act(() => calls[0]!.handlers.onSubagentWaiting!({ id: "s", waiting: false }));
    assert.equal(waiting(), false);
  } finally {
    await unmount();
  }
});

test("Stop ends work that an earlier turn left running, and never the turn that runs now", async () => {
  const g = globalThis as {
    backgroundStops?: string[][];
    subagentStops?: string[];
    subagentStopOutcome?: string;
    toastErrors?: string[];
  };
  g.toastErrors = [];
  const { agent, calls, act, unmount } = await mount();
  const left = (id: string, payload: Record<string, unknown>, tool = "Agent") =>
    ({ id, tool, reason: "", status: "done", startedAt: 1, endedAt: 2, payload }) as const;
  const shell = { arguments: { cmd: "npm start" }, result: "Process running with session ID 7" };
  const agentWork = { kind: "subagent", background: true, stoppable: true };
  const payloadOf = (id: string) =>
    agent().messages.flatMap((m) => m.toolCalls ?? []).find((c) => c.id === id)?.payload;
  try {
    await act(() =>
      agent().openConversation("c1", [
        { role: "user", content: "one" },
        {
          role: "assistant",
          content: "",
          toolCalls: [
            left("sh", shell, "exec_command"),
            left("ag", agentWork),
            // A chat from before the field was stored.
            left("old", { kind: "subagent", background: true }),
            left("bound", { ...agentWork, stoppable: false }),
            left("over", { ...agentWork, backgroundEnd: "completed" }),
          ],
        },
      ]),
    );
    await act(() => agent().send("two"));

    g.subagentStopOutcome = "failed";
    await act(() => agent().stopSubagent("sh"));
    assert.equal(payloadOf("sh")?.backgroundEnd, undefined, "no confirmed stop, no end");
    assert.equal(g.toastErrors.length, 1);
    assert.equal(calls[0]!.handlers.signal.aborted, false, "the turn goes on");

    g.subagentStopOutcome = "cancelled";
    g.backgroundStops = [];
    await act(() => agent().stopAllSubagents());
    assert.deepEqual(g.backgroundStops, [["old", "c1"], ["ag", "c1"], ["sh", "c1"]], "only work that a stop can reach");
    for (const id of ["sh", "ag", "old"]) {
      assert.equal(payloadOf(id)?.backgroundEnd, "cancelled");
      assert.equal(payloadOf(id)?.backgroundReason, "user");
    }
    assert.equal(calls[0]!.handlers.signal.aborted, false);
  } finally {
    delete g.backgroundStops;
    delete g.subagentStops;
    delete g.subagentStopOutcome;
    delete g.toastErrors;
    await unmount();
  }
});

test("Stop all ends the reply when work in it has no stop of its own", async () => {
  const g = globalThis as { backgroundStops?: string[][]; subagentStops?: string[] };
  g.backgroundStops = [];
  g.subagentStops = [];
  const { agent, calls, act, unmount } = await mount();
  try {
    await act(() => agent().send("one"));
    const { handlers } = calls[0]!;
    await act(() => {
      handlers.onToolStart!({ id: "sh", tool: "bash", reason: "", arguments: { command: "npm start" }, kind: "command" });
      handlers.onToolEnd!({ id: "sh", tool: "bash", status: "ok", result: "", background: true, stoppable: false });
    });
    await act(() => agent().stopAllSubagents());
    assert.equal(handlers.signal.aborted, true);
    assert.deepEqual([g.backgroundStops, g.subagentStops], [[], []], "no stop call that cannot work");
    const payload = agent().messages.at(-1)!.toolCalls![0]!.payload!;
    assert.equal(payload.backgroundEnd, "lost");
  } finally {
    delete g.backgroundStops;
    delete g.subagentStops;
    await unmount();
  }
});

test("a mid-turn context report keeps the cost of the last full one", async () => {
  const { agent, calls, act, unmount } = await mount();
  const numbers = { contextWindow: 1000, inputTokens: null, cachedInputTokens: null, outputTokens: null };
  try {
    await act(() => agent().send("one"));
    await act(() => calls[0]!.handlers.onContextUsage!({ ...numbers, usedTokens: 100, costUsd: 0.5 }));
    await act(() => calls[0]!.handlers.onContextUsage!({ ...numbers, usedTokens: 150, costUsd: null }, true));
    assert.equal(agent().contextUsage?.usedTokens, 150);
    assert.equal(agent().contextUsage?.costUsd, 0.5);
  } finally {
    await unmount();
  }
});

test("a turn that followed the server's own turn tells the panel, once per such turn", async () => {
  const { agent, calls, afterWake, act, unmount } = await mount();
  try {
    await act(() => agent().send("one"));
    await act(() => {
      calls[0]!.handlers.onConversationMeta!({ conversation_id: "c1", title: "one" });
      calls[0]!.handlers.onDone!(done);
      calls[0]!.close();
    });
    assert.deepEqual(afterWake, []);
    await act(() => agent().send("two"));
    await act(() => calls[1]!.handlers.onConversationMeta!({ conversation_id: "c1", title: "one", after_wake: true }));
    assert.equal(afterWake.length, 1);
    assert.equal(afterWake[0], agent().conversationId);
  } finally {
    await unmount();
  }
});

test("a retry after the server's own turn resends the user's words, not the wake text", async () => {
  const { agent, calls, act, unmount } = await mount();
  try {
    await act(() =>
      agent().openConversation("c1", [
        { role: "user", content: "mine" },
        { role: "assistant", content: "started" },
        { role: "user", content: BACKGROUND_WAKE, hidden: true },
        { role: "assistant", content: "it ended" },
      ]),
    );
    await act(() => agent().retry());
    assert.equal(calls.length, 1);
    assert.equal(calls[0]!.req.user_message, "mine");
  } finally {
    await unmount();
  }
});

const said = (...texts: string[]) =>
  texts.map((content, i) => ({ role: i % 2 ? ("assistant" as const) : ("user" as const), content }));
const texts = (agent: Agent) => agent.messages.map((m) => m.content);

/** Run one finished turn of chat ``c1``, with a goal when asked. */
async function firstTurn({ agent, calls, act }: Awaited<ReturnType<typeof mount>>, goal = false) {
  await act(() => agent().send("one"));
  const h = calls[0]!.handlers;
  await act(() => h.onConversationMeta!({ conversation_id: "c1", title: "one" }));
  if (goal) await act(() => h.onGoalUpdate!({ objective: "Ship it", status: "active" } as never));
  await act(() => h.onContextUsage!({ used_tokens: 10, max_tokens: 100 }));
  await act(() => {
    h.onDone!(done);
    calls[0]!.close();
  });
}

/** Saved messages as a chat read gives them. */
const at = (messages: Agent["messages"]): SavedMessages => ({ messages, updatedAt: "2026-01-01T00:00:00Z" });

test("a reload after the server's own turn keeps the queue that Stop holds, the goal and the context use", async () => {
  const hook = await mount();
  const { agent, calls, act, unmount } = hook;
  try {
    await firstTurn(hook, true);
    await act(() => agent().send("two"));
    await act(() => agent().midTurn.queue("later"));
    await act(() => agent().stop());
    const key = agent().sessionKey;
    const usage = agent().contextUsage;
    assert.ok(usage);
    const saved = said("one", "hi", "two", "", "woke", "it ended");
    await React.act(async () => {
      assert.equal(await agent().reloadConversation("c1", async () => at(saved)), true);
    });
    assert.deepEqual(texts(agent()), saved.map((m) => m.content));
    assert.equal(agent().sessionKey, key);
    assert.deepEqual(agent().midTurn.queued.map((q) => q.text), ["later"]);
    assert.equal(agent().midTurn.paused, true);
    assert.equal(agent().goal?.objective, "Ship it");
    assert.equal(agent().contextUsage, usage);
    assert.equal(calls.length, 2);
  } finally {
    await unmount();
  }
});

test("a reloaded chat shows the new reply after a switch to another chat and back", async () => {
  const hook = await mount();
  const { agent, act, unmount } = hook;
  try {
    await firstTurn(hook, true);
    await React.act(async () => {
      await agent().reloadConversation("c1", async () => at(said("one", "hi", "woke", "it ended")));
    });
    await act(() => agent().openConversation("c2", []));
    await act(() => assert.equal(agent().activateConversation("c1"), true));
    assert.equal(texts(agent()).at(-1), "it ended");
    assert.equal(agent().goal?.objective, "Ship it");
  } finally {
    await unmount();
  }
});

test("a reload that answers after a new turn started leaves that turn alone", async () => {
  const hook = await mount();
  const { agent, calls, act, unmount } = hook;
  try {
    await firstTurn(hook);
    let answer!: (saved: SavedMessages) => void;
    const reload = agent().reloadConversation("c1", () => new Promise((resolve) => (answer = resolve)));
    await act(() => agent().send("two"));
    let taken = true;
    await React.act(async () => {
      answer(at(said("one", "hi", "woke", "it ended")));
      taken = await reload;
    });
    assert.equal(taken, false);
    assert.equal(agent().status, "streaming");
    assert.deepEqual(texts(agent()), ["one", "hi", "two", ""]);
    assert.equal(calls[1]!.handlers.signal.aborted, false);
  } finally {
    await unmount();
  }
});

test("a reload that answers after a whole new turn reads the chat again", async () => {
  const hook = await mount();
  const { agent, calls, act, unmount } = hook;
  try {
    await firstTurn(hook);
    const answers: Array<(saved: SavedMessages) => void> = [];
    const reload = agent().reloadConversation("c1", () => new Promise((resolve) => answers.push(resolve)));
    await act(() => agent().send("two"));
    await act(() => {
      calls[1]!.handlers.onDone!(done);
      calls[1]!.close();
    });
    await act(() => answers[0]!(at(said("one", "hi", "woke", "it ended"))));
    assert.deepEqual(texts(agent()).slice(0, 3), ["one", "hi", "two"]);
    const saved = said("one", "hi", "woke", "it ended", "two", "hi");
    await React.act(async () => {
      answers[1]!(at(saved));
      assert.equal(await reload, true);
    });
    assert.deepEqual(texts(agent()), saved.map((m) => m.content));
  } finally {
    await unmount();
  }
});

test("a reload keeps a message that Stop cut off before the server saved it", async () => {
  const hook = await mount();
  const { agent, act, unmount } = hook;
  try {
    await firstTurn(hook);
    await act(() => agent().send("unsent"));
    await act(() => agent().stop());
    const wake = said("one", "hi", BACKGROUND_WAKE, "it ended").map((m) =>
      m.content === BACKGROUND_WAKE ? { ...m, hidden: true } : m,
    );
    await React.act(async () => {
      await agent().reloadConversation("c1", async () => at(wake));
    });
    assert.deepEqual(texts(agent()), ["one", "hi", BACKGROUND_WAKE, "it ended", "unsent", ""]);
    await React.act(async () => {
      await agent().reloadConversation("c1", async () => at([...wake, ...said("unsent")]));
    });
    assert.deepEqual(texts(agent()), ["one", "hi", BACKGROUND_WAKE, "it ended", "unsent"]);
  } finally {
    await unmount();
  }
});

/** The chat of a tab with the panel's own readers: ``list`` is one list read. */
async function followedChat() {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  Object.assign(globalThis, { window: dom.window, document: dom.window.document, IS_REACT_ACT_ENVIRONMENT: true });
  const calls: Call[] = [];
  Object.assign(globalThis, { agentTestCalls: calls });
  const reloadWith = panelReload();
  const server = { saved: [] as Agent["messages"], reads: 0, resyncs: 0 };
  let saves = 0;
  const savedTime = () => new Date(Date.UTC(2026, 0, 1) + saves * 1000).toISOString();
  let agent!: Agent;
  type Row = { id: string; activity: string; updatedAt: string; startMark: string | null };
  function Probe({ rows }: { rows: Row[] }) {
    agent = useGeneralistAgent({ wizardState: {} as never, trustMode: "supervised" });
    const { conversationId: id, status, reloadConversation } = agent;
    const busy = status === "streaming" || status === "queued";
    const working = React.useMemo(
      () => new Set(rows.filter((r) => r.activity === "working").map((r) => r.id)),
      [rows],
    );
    const resync = React.useCallback(() => void server.resyncs++, []);
    const reload = React.useMemo(
      () =>
        reloadWith({
          reloadLiveChat: reloadConversation,
          getConversation: async () => (server.reads++, { messages: server.saved, updatedAt: savedTime() }),
          hideKickoffs: (m: unknown) => m,
          noteMissedReply: () => {},
        }) as unknown as (id: string) => Promise<boolean>,
      [reloadConversation],
    );
    const read = useOneReadAtATime(reload);
    useResyncOnTurnEnd(agent.busyConversationIds, resync);
    useReloadOnServerTurn(id, busy, working, rows, agent.savedAt, read);
    useFollowStartSteps(id, busy, rows, read);
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  // The hook shows streamed text on the next frame.
  const frame = () => React.act(async () => new Promise((resolve) => setTimeout(resolve, 60)));
  const list = (activity: "idle" | "working", startMark: string | null = null) =>
    React.act(async () => {
      if (activity === "idle") saves++;
      const rows = [{ id: "c1", activity, updatedAt: savedTime(), startMark }];
      root.render(React.createElement(Probe, { rows }));
    });
  await list("idle");
  return {
    agent: () => agent,
    server,
    list,
    act: (fn: () => void) => React.act(async () => fn()),
    /** Send a message, which the server saves with this id, and stream the first reply text. */
    stream: async (text: string, id: number, reply: string) => {
      await React.act(async () => agent.send(text));
      server.saved = [...server.saved, { role: "user", content: text, id }, starting("one")];
      const { handlers } = calls.at(-1)!;
      await React.act(async () => {
        handlers.onConversationMeta!({ conversation_id: "c1", title: "t", user_message_id: id });
        handlers.onMessagePatch!(reply, null);
      });
      await frame();
    },
    /** The running turn streams more reply text. */
    more: async (reply: string) => {
      await React.act(async () => calls.at(-1)!.handlers.onMessagePatch!(reply, null));
      await frame();
    },
    /** The running turn streams the steps of its sandbox start. */
    startSteps: (problem: string) =>
      React.act(async () =>
        calls.at(-1)!.handlers.onStartSteps!([...starting(problem).startSteps!]),
      ),
    /** The agent reads a steer, which the server saves with this id. */
    steer: async (text: string, id: number) => {
      server.saved = [...server.saved, { role: "user", content: text, id }];
      await React.act(async () =>
        calls.at(-1)!.handlers.onSteerApplied!({ ids: [`s${id}`], text, message_id: id }),
      );
    },
    /** The server saves this reply to the newest message. */
    save: (reply: string) => {
      server.saved = [...server.saved.slice(0, -1), { role: "assistant", content: reply }];
    },
    shown: () => agent.messages.map((m) => m.content),
    unmount: () => React.act(async () => root.unmount()),
  };
}

/** The reply the client shows for a saved turn that has only its sandbox start. */
const starting = (problem: string): Agent["messages"][number] => ({
  role: "assistant",
  content: "",
  startSteps: [{ id: "setup", state: "failed", problem }],
});

for (const [when, during] of [
  ["before the first list read of the turn", null],
  ["after a list read showed the turn", "7:a"],
] as const) {
  test(`Stop during a sandbox start ${when} keeps the partial reply until the server saves it`, async () => {
    const { agent, server, list, act, stream, save, shown, unmount } = await followedChat();
    try {
      await stream("one", 7, "I look first.");
      if (during) await list("working", during);
      await act(() => agent().stop());
      assert.equal(server.resyncs, 1);
      // A failed list read brings no rows, so nothing changes.
      assert.deepEqual(shown(), ["one", "I look first."]);
      for (const mark of ["7:b", "7:c"]) {
        server.saved = [...server.saved.slice(0, -1), starting(mark)];
        await list("working", mark);
        assert.deepEqual(shown(), ["one", "I look first."], mark);
        // The steps of the start still move under the kept text.
        assert.deepEqual(agent().messages.at(-1)?.startSteps, starting(mark).startSteps);
      }
      save("I look first. Stopped.");
      await list("idle");
      assert.deepEqual(shown(), ["one", "I look first. Stopped."]);
    } finally {
      await unmount();
    }
  });
}

test("a stopped turn that ends before the next list read keeps its reply", async () => {
  const { agent, list, act, stream, save, shown, unmount } = await followedChat();
  try {
    await stream("one", 7, "I look first.");
    await act(() => agent().stop());
    save("I look first.");
    await list("idle");
    assert.deepEqual(shown(), ["one", "I look first."]);
  } finally {
    await unmount();
  }
});

test("a new turn right after a Stop streams, and a Stop of it keeps both replies", async () => {
  const { agent, server, list, act, stream, save, shown, unmount } = await followedChat();
  try {
    await stream("one", 7, "first");
    await act(() => agent().stop());
    await list("working", "7:a");
    save("first");
    await stream("two", 9, "second");
    const reads = server.reads;
    // The row can still show the turn before this one.
    for (const mark of ["7:a", null, "9:a"]) await list("working", mark);
    assert.equal(server.reads, reads);
    await act(() => agent().stop());
    await list("working", "9:b");
    assert.deepEqual(shown(), ["one", "first", "two", "second"]);
    save("second, saved");
    await list("idle");
    assert.deepEqual(shown(), ["one", "first", "two", "second, saved"]);
  } finally {
    await unmount();
  }
});

for (const mark of ["9:a", null]) {
  test(`a tab follows the turn that another tab sends after its Stop, ${mark ? "with" : "without"} a sandbox start`, async () => {
    const { agent, server, list, act, stream, save, shown, unmount } = await followedChat();
    try {
      await stream("one", 7, "first");
      await act(() => agent().stop());
      await list("working", "7:a");
      // No list read shows the chat idle between the two turns.
      save("first");
      server.saved = [...server.saved, { role: "user", content: "other tab", id: 9 }, starting("box")];
      await list("working", mark);
      assert.deepEqual(shown(), ["one", "first", "other tab", ""]);
      save("done");
      await list("idle");
      assert.deepEqual(shown(), ["one", "first", "other tab", "done"]);
    } finally {
      await unmount();
    }
  });
}

test("a switch away and back after a Stop shows the saved chat and follows it", async () => {
  const { agent, server, list, act, stream, save, shown, unmount } = await followedChat();
  try {
    await stream("one", 7, "first");
    await act(() => agent().stop());
    await list("working", "7:a");
    await act(() => agent().openConversation("c2", []));
    // The panel reads a chat whose session is gone.
    if (!agent().activateConversation("c1")) await act(() => agent().openConversation("c1", server.saved));
    server.saved = [...server.saved.slice(0, -1), starting("next step")];
    await list("working", "7:b");
    assert.deepEqual(agent().messages.at(-1)?.startSteps, starting("next step").startSteps);
    save("first");
    await list("idle");
    assert.deepEqual(shown(), ["one", "first"]);
  } finally {
    await unmount();
  }
});

test("a reload keeps a shown reply that holds work, and takes the saved start for one that does not", async () => {
  const { agent, act, unmount } = await mount();
  const user = { role: "user", content: "one", id: 7 } as const;
  const reply = { role: "assistant", content: "" } as const;
  try {
    for (const [shown, kept] of [
      [[user, { ...reply, content: "text" }], true],
      [[user, { ...reply, toolCalls: [{ id: "t", tool: "x", reason: "", status: "done", startedAt: 1, endedAt: 2 }] }], true],
      [[user, { ...reply, thinkingSegments: [{ text: "hm" }] as never }], true],
      [[user, { ...reply, plan: "first this" }], true],
      [[user, reply], false],
      [[user], false],
    ] as [Agent["messages"], boolean][]) {
      await act(() => agent().openConversation("c1", shown));
      const saved = [user, starting("now")];
      await React.act(async () => void (await agent().reloadConversation("c1", async () => at(saved))));
      const last = { ...shown.at(-1)!, startSteps: saved[1]!.startSteps };
      assert.deepEqual(agent().messages, kept ? [user, last] : saved);
    }
  } finally {
    await unmount();
  }
});

/** The start steps that a chat shows, by the place of their message. */
const shownStarts = (messages: Agent["messages"]) =>
  messages.flatMap((m, i) => (m.startSteps ? [[i, m.startSteps[0]!.problem]] : []));

// Each list is one turn: the reply text before the first steer, then after each steer.
for (const parts of [
  ["before"],
  ["before", ""],
  ["", "after"],
  ["before", "after"],
  ["before", "", ""],
  ["before", "between", ""],
  ["before", "", "after"],
  ["", "between", ""],
  ["before", "between", "after"],
]) {
  test(`Stop during a sandbox start keeps the reply around ${parts.length - 1} steers: ${JSON.stringify(parts)}`, async () => {
    const chat = await followedChat();
    const { agent, server, list, act, shown } = chat;
    try {
      await chat.stream("one", 7, parts[0]!);
      await chat.startSteps("7:a");
      await list("working", "7:a");
      for (const [i, part] of parts.slice(1).entries()) {
        await chat.steer(`steer ${i}`, 9 + i);
        // The setup goes on under the steer, and its steps show one time.
        await chat.startSteps(`live ${i}`);
        assert.deepEqual(shownStarts(agent().messages), [[1, `live ${i}`]]);
        if (part) await chat.more(part);
      }
      await act(() => agent().midTurn.queue("later"));
      const before = shown();
      for (const part of parts) assert.ok(before.includes(part) || !part);
      await act(() => agent().stop());
      for (const mark of ["7:b", "7:c"]) {
        server.saved = server.saved.map((m) => (m.startSteps ? starting(mark) : m));
        await list("working", mark);
        assert.deepEqual(shown(), before, mark);
        assert.deepEqual(shownStarts(agent().messages), [[1, mark]]);
      }
      // The server saves the whole reply under the last steer.
      const reply = { role: "assistant" as const, content: `${parts.join("")}, saved` };
      server.saved =
        parts.length > 1
          ? [...server.saved, reply]
          : [server.saved[0]!, { ...server.saved[1]!, ...reply }];
      await list("idle");
      assert.deepEqual(agent().messages, server.saved);
      assert.deepEqual(
        agent().midTurn.queued.map((q) => q.text),
        ["later"],
      );
      assert.equal(agent().midTurn.paused, true);
    } finally {
      await chat.unmount();
    }
  });
}

test("a reload keeps an unsaved reply above later messages only while the saved chat has no newer one", async () => {
  const { agent, act, unmount } = await mount();
  const user = (id: number | undefined, content = `m${id}`) => ({
    role: "user" as const,
    content,
    id,
  });
  const reply = (content: string) => ({ role: "assistant" as const, content });
  const started = (content: string, problem = "now") => ({ ...starting(problem), content });
  const steered = [user(7), started("text", "old"), user(9), reply("")];
  try {
    for (const [name, shown, saved, wanted] of [
      [
        "steer",
        steered,
        [user(7), starting("now"), user(9)],
        [user(7), started("text"), user(9), reply("")],
      ],
      ["steer with no steps yet", steered, [user(7), user(9)], steered],
      [
        "steer read after the stream ended, so without its id",
        [user(7), started("text", "old"), user(undefined, "m9")],
        [user(7), starting("now"), user(9)],
        [user(7), started("text"), user(undefined, "m9")],
      ],
      [
        "steps first seen after a steer that has no reply above it",
        [user(7), user(9), reply("text")],
        [user(7), starting("now"), user(9)],
        [user(7), user(9), started("text")],
      ],
      [
        "message that Stop cut off before the server saved it, with steps first seen now",
        [user(7), reply("text"), user(undefined, "unsent"), reply("")],
        [user(7), starting("now")],
        [user(7), started("text"), user(undefined, "unsent"), reply("")],
      ],
      [
        "message that Stop cut off before the server saved it",
        [user(7), started("text", "old"), user(undefined, "unsent"), reply("")],
        [user(7), starting("now")],
        [user(7), started("text"), user(undefined, "unsent"), reply("")],
      ],
      [
        "saved reply under the steer",
        steered,
        [user(7), starting("now"), user(9), reply("saved")],
        null,
      ],
      ["saved reply above the steer", steered, [user(7), started("saved"), user(9)], null],
      ["message of another tab", steered, [user(7), starting("now"), user(9), user(11)], null],
      [
        "another message in place of the steer",
        steered,
        [user(7), starting("now"), user(11)],
        null,
      ],
      ["steer that another tab took back", steered, [user(7), starting("now")], null],
      ["message that another tab took back", steered, [user(5), reply("zero")], null],
      [
        "steps of an older turn",
        [user(5), started("zero", "older"), user(7), reply("text")],
        [user(5), started("zero", "older"), user(7)],
        [user(5), started("zero", "older"), user(7), reply("text")],
      ],
    ] as [string, Agent["messages"], Agent["messages"], Agent["messages"] | null][]) {
      await act(() => agent().openConversation("c1", shown));
      await React.act(async () => void (await agent().reloadConversation("c1", async () => at(saved))));
      if (wanted) assert.deepEqual(agent().messages, wanted, name);
      // The old reply goes; a message that only this tab shows can stay under the saved chat.
      else assert.deepEqual(agent().messages.slice(0, saved.length), saved, name);
      if (!wanted) assert.ok(!texts(agent()).includes("text"), name);
    }
  } finally {
    await unmount();
  }
});

test("a reload whose read fails says so once, keeps the chat, and does not read again", async () => {
  const hook = await mount();
  const { agent, unmount } = hook;
  try {
    await firstTurn(hook);
    let reads = 0;
    let taken = true;
    await React.act(async () => {
      taken = await agent().reloadConversation("c1", async () => (reads++, null));
    });
    assert.equal(taken, false);
    assert.equal(reads, 1);
    assert.deepEqual(texts(agent()), ["one", "hi"]);
  } finally {
    await unmount();
  }
});

test("a reload leaves a failed turn on view with its error", async () => {
  const hook = await mount();
  const { agent, calls, act, unmount } = hook;
  try {
    await firstTurn(hook);
    await act(() => agent().send("two"));
    await act(() => calls[1]!.handlers.onError!("socket closed"));
    let taken = true;
    await React.act(async () => {
      taken = await agent().reloadConversation("c1", async () => at(said("one", "hi")));
    });
    assert.equal(taken, false);
    assert.ok(agent().error);
    assert.deepEqual(texts(agent()).slice(0, 3), ["one", "hi", "two"]);
  } finally {
    await unmount();
  }
});

test("the outcome of a script reaches its row before a reload", async () => {
  const { agent, calls, act, unmount } = await mount();
  try {
    await act(() => agent().send("go"));
    const h = calls[0]!.handlers;
    const outcome = { state: "time", calls: 3, output: ["one"] };
    await act(() => h.onToolStart!({ id: "r1", tool: "run_code", arguments: { code: "1" } } as never));
    await act(() => h.onToolEnd!({ id: "r1", tool: "run_code", status: "error", result: "x", outcome } as never));
    const row = agent().messages.at(-1)!.toolCalls!.find((call) => call.id === "r1")!;
    assert.deepEqual(row.payload!.outcome, outcome);
  } finally {
    await unmount();
  }
});

test("a lost connection ends a script and its calls as stopped, and another call as failed", async () => {
  const { agent, calls, act, unmount } = await mount();
  try {
    await act(() => agent().send("go"));
    const h = calls[0]!.handlers;
    await act(() => h.onToolStart!({ id: "direct", tool: "read_file", arguments: {} } as never));
    await act(() => h.onToolStart!({ id: "code", tool: "run_code", arguments: {}, kind: "code" } as never));
    await act(() =>
      h.onToolStart!({ id: "nested", tool: "send_mail", arguments: {}, parentId: "code" } as never),
    );
    await act(() => h.onError!("socket closed"));
    assert.deepEqual(
      agent().messages.at(-1)!.toolCalls!.map((c) => [c.id, c.status, c.payload?.stopped === true]),
      [
        ["direct", "error", false],
        ["code", "done", true],
        ["nested", "done", true],
      ],
    );
  } finally {
    await unmount();
  }
});

test("/loop during a reply waits its turn and does not stop the reply", async () => {
  // Runs the panel's own command body: node cannot load the panel itself.
  const panel = readFileSync(new URL("../components/GeneralistPanel.tsx", import.meta.url), "utf8");
  const body = /case "loop":([\s\S]*?)\n        case "copy"/.exec(panel)![1]!;
  const loop = new Function("agent", "arg", "setupChat", "toast", "msg", "formatMsg", "activeBusy", "refusesCli", body);
  const run = (agent: Agent, refused = false) =>
    loop(agent, "10m check", false, {}, String, (_: string, p: { request: string }) => `LOOP ${p.request}`, agent.status === "streaming", () => refused);
  const { agent, calls, act, unmount } = await mount();
  try {
    await act(() => run(agent(), true));
    assert.equal(calls.length, 0, "the organization does not allow the CLI");
    await act(() => agent().send("long task"));
    await act(() => calls[0]!.handlers.onConversationMeta!({ conversation_id: "c1", title: "t" }));
    await act(() => run(agent()));
    assert.equal(calls[0]!.handlers.signal.aborted, false);
    assert.equal(calls.length, 1);
    assert.deepEqual(agent().midTurn.queued.map((q) => q.text), ["LOOP 10m check"]);
    await act(() => calls[0]!.handlers.onDone!(done));
    await act(() => {});
    assert.equal(calls.length, 2);
    assert.equal(calls[1]!.req.user_message, "LOOP 10m check");
    await act(() => calls[1]!.handlers.onDone!(done));
    await act(() => run(agent()));
    assert.equal(calls.length, 3);
  } finally {
    await unmount();
  }
});

/**
 * One tab on one saved chat: the real hooks and the panel's own reload, with a server that keeps
 * the messages and their saved time. ``poll`` is the tab's next list read.
 */
async function savedChat(view: (agent: Agent) => React.ReactNode = () => null) {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  Object.assign(globalThis, { window: dom.window, document: dom.window.document, IS_REACT_ACT_ENVIRONMENT: true });
  const calls: Call[] = [];
  Object.assign(globalThis, { agentTestCalls: calls });
  const reloadWith = panelReload();
  const command = (payload: object) => ({
    id: "sh",
    tool: "exec_command",
    status: "done",
    startedAt: 1,
    payload: { arguments: { cmd: "npm start" }, result: "Process running with session ID 7", ...payload },
  });
  const server = { now: 0, reads: 0, missed: 0, offline: false, messages: [] as Agent["messages"] };
  const write = (messages: Agent["messages"]) => {
    const updated_from = server.now ? time(server.now) : null;
    server.messages = messages;
    return { updated_from, updated_at: time(++server.now) };
  };
  const idle = new Set<string>();
  let agent!: Agent;
  let setRows!: (rows: { id: string; updatedAt: string }[]) => void;
  function Probe() {
    const [rows, set] = React.useState<{ id: string; updatedAt: string }[]>([]);
    setRows = set;
    agent = useGeneralistAgent({
      wizardState: {} as never,
      trustMode: "supervised",
      onConversationMeta: (id, _title, _ctx, updatedAt) =>
        set([{ id, updatedAt: updatedAt ?? new Date().toISOString() }]),
    });
    const reload = reloadWith({
      reloadLiveChat: agent.reloadConversation,
      getConversation: async () => {
        server.reads++;
        return server.offline ? null : { messages: server.messages, updatedAt: time(server.now) };
      },
      hideKickoffs: (m: unknown) => m,
      noteMissedReply: () => server.missed++,
    });
    const latest = React.useRef(reload);
    latest.current = reload;
    const stable = React.useCallback((id: string) => void latest.current(id), []);
    const busy = agent.status === "streaming" || agent.status === "queued";
    const refused = agent.errorCode === "agent.schedule.running";
    useReloadOnServerTurn(agent.conversationId, busy, idle, rows, agent.savedAt, stable, refused);
    return view(agent);
  }
  const root = createRoot(document.getElementById("root")!);
  const act = (work: () => unknown) => React.act(async () => void (await work()));
  await act(() => root.render(React.createElement(Probe)));
  const user = (content: string) => [...server.messages, { role: "user", content }] as Agent["messages"];
  const send = async (text: string) => {
    await act(() => agent.send(text));
    const call = calls.at(-1)!;
    await act(() => call.handlers.onConversationMeta!({ conversation_id: "c1", title: "t", ...write(user(text)) }));
    return call;
  };
  /** Save a reply that leaves a command running. */
  const reply = () =>
    write([
      ...server.messages,
      { role: "assistant", content: "hi", toolCalls: [command({})] } as never,
    ]);
  return {
    server,
    send,
    reply,
    /** Save a reply with no command. */
    plainReply: () => write([...server.messages, { role: "assistant", content: "hi" }] as Agent["messages"]),
    act,
    agent: () => agent,
    finish: (call: Call, times: object) =>
      act(() => {
        call.handlers.onDone!({ ...done, ...times });
        call.close();
      }),
    /** The server stores the command's end, and this tab gets no event. */
    end: () =>
      write(
        server.messages.map((m) =>
          m.toolCalls ? { ...m, toolCalls: [command({ backgroundEnd: "completed" })] as never } : m,
        ),
      ),
    open: () => act(() => agent.openConversation("c1", server.messages, { savedAt: time(server.now) })),
    poll: () => act(() => setRows([{ id: "c1", updatedAt: time(server.now) }])),
    shownEnd: () =>
      agent.messages.flatMap((m) => m.toolCalls ?? []).find((c) => c.id === "sh")?.payload?.backgroundEnd,
    unmount: () => act(() => root.unmount()),
  };
}

type SavedChat = Awaited<ReturnType<typeof savedChat>>;
/** How each case gets a chat whose saved end this tab did not get. */
const MISSED_ENDS: Record<string, (chat: SavedChat) => Promise<void>> = {
  "after the first turn of a new chat": async (chat) => {
    await chat.finish(await chat.send("one"), chat.reply());
    chat.end();
  },
  "after a turn of a chat opened from the list": async (chat) => {
    chat.server.messages = said("old", "reply") as never;
    chat.server.now = 1;
    await chat.open();
    await chat.finish(await chat.send("one"), chat.reply());
    chat.end();
  },
  "after a turn that Stop ended": async (chat) => {
    await chat.send("one");
    await chat.act(() => chat.agent().stop());
    chat.reply();
    chat.end();
  },
  "between the chat's load and the first list read": async (chat) => {
    chat.reply();
    await chat.open();
    chat.end();
  },
  "before this tab's next message": async (chat) => {
    await chat.finish(await chat.send("one"), chat.reply());
    chat.end();
    const next = await chat.send("two");
    await chat.finish(next, chat.plainReply());
  },
  "while another chat showed": async (chat) => {
    const call = await chat.send("one");
    // The tab keeps a chat with a goal, so the switch back loads nothing.
    await chat.act(() => call.handlers.onGoalUpdate!({ objective: "Ship it", status: "active" } as never));
    await chat.finish(call, chat.reply());
    await chat.act(() => chat.agent().openConversation("c2", []));
    chat.end();
    await chat.poll();
    await chat.act(() => assert.equal(chat.agent().activateConversation("c1"), true));
  },
};
for (const [when, arrange] of Object.entries(MISSED_ENDS)) {
  test(`an end that the server saved ${when} shows after one read`, async () => {
    const chat = await savedChat();
    try {
      await arrange(chat);
      for (let i = 0; i < 4; i++) await chat.poll();
      assert.equal(chat.shownEnd(), "completed");
      assert.equal(chat.server.reads, 1);
    } finally {
      await chat.unmount();
    }
  });
}

test("a chat that nothing else changed is never read again, after a load and after its own turns", async () => {
  const chat = await savedChat();
  try {
    await chat.finish(await chat.send("one"), chat.reply());
    await chat.poll();
    await chat.finish(await chat.send("two"), chat.plainReply());
    await chat.poll();
    await chat.open();
    await chat.poll();
    await chat.poll();
    assert.equal(chat.server.reads, 0);
  } finally {
    await chat.unmount();
  }
});

test("a chat whose read fails, or whose turn failed, is read once for each saved time", async () => {
  const chat = await savedChat();
  try {
    await chat.finish(await chat.send("one"), chat.reply());
    chat.server.offline = true;
    chat.end();
    for (let i = 0; i < 4; i++) await chat.poll();
    assert.deepEqual([chat.server.reads, chat.server.missed], [1, 1]);
    chat.server.offline = false;
    const failed = await chat.send("two");
    await chat.act(() => failed.handlers.onError!("model failed"));
    // The error stays on view, so each saved time is noted once for later and nothing is read.
    chat.plainReply();
    for (let i = 0; i < 4; i++) await chat.poll();
    assert.deepEqual([chat.server.reads, chat.server.missed], [1, 3]);
    assert.ok(chat.agent().error);
  } finally {
    await chat.unmount();
  }
});

test("a turn on a copy whose saved time is not known is followed by one read", async () => {
  const chat = await savedChat();
  try {
    chat.reply();
    chat.end();
    await chat.act(() => chat.agent().openConversation("c1", said("one", "hi") as never));
    await chat.finish(await chat.send("two"), chat.plainReply());
    for (let i = 0; i < 4; i++) await chat.poll();
    assert.equal(chat.shownEnd(), "completed");
    assert.equal(chat.server.reads, 1);
  } finally {
    await chat.unmount();
  }
});

test("Stop all after a reload shows the saved end of each subagent that is over", async () => {
  const g = globalThis as Record<string, unknown>;
  const { agent, act, unmount } = await mount();
  const chat = (end: Record<string, unknown>) =>
    [
      { role: "user", content: "one" },
      {
        role: "assistant",
        content: "",
        // The second row is from before the server stored `stoppable`.
        toolCalls: [{ stoppable: true }, {}].map((payload, i) => ({
          id: `a${i}`,
          tool: "Agent",
          reason: "",
          status: "done",
          startedAt: 1,
          endedAt: 2,
          payload: { kind: "subagent", background: true, ...payload, ...end },
        })),
      },
    ] as Agent["messages"];
  try {
    g.toastErrors = [];
    g.subagentStopOutcome = "ended";
    g.savedDetail = { messages: chat({ backgroundEnd: "lost", backgroundReason: "cli_closed" }) };
    await act(() => agent().openConversation("c1", chat({})));
    await act(() => agent().stopAllSubagents());
    const rows = agent().messages.at(-1)!.toolCalls!;
    assert.deepEqual(rows.map((c) => c.payload?.backgroundEnd), ["lost", "lost"]);
    assert.deepEqual(g.toastErrors, []);
  } finally {
    delete g.toastErrors;
    delete g.subagentStopOutcome;
    delete g.savedDetail;
    await unmount();
  }
});

for (const outcome of ["ended", "unknown"]) {
  test(`Stop on a command that is over (${outcome}) shows its saved end`, async () => {
    const g = globalThis as Record<string, unknown>;
    const chat = await savedChat();
    try {
      chat.reply();
      await chat.open();
      g.toastErrors = [];
      g.subagentStopOutcome = outcome;
      // The server has no end yet: the row stays, and only an unknown command is an error.
      g.savedDetail = { messages: chat.server.messages };
      await chat.act(() => chat.agent().stopSubagent("sh"));
      assert.equal(chat.shownEnd(), undefined);
      assert.equal((g.toastErrors as unknown[]).length, outcome === "ended" ? 0 : 1);
      chat.end();
      g.savedDetail = { messages: chat.server.messages };
      await chat.act(() => chat.agent().stopSubagent("sh"));
      assert.equal(chat.shownEnd(), "completed");
      assert.equal((g.toastErrors as unknown[]).length, outcome === "ended" ? 0 : 1);
    } finally {
      delete g.toastErrors;
      delete g.subagentStopOutcome;
      delete g.savedDetail;
      await chat.unmount();
    }
  });
}
test("a turn sends its tagged models with their effort, and an edit and a retry send them again", async () => {
  const { agent, calls, act, unmount } = await mount();
  const gpt = { value: "codex-cli/gpt", label: "GPT-6 · Codex" };
  const modelTags = [{ ...gpt, effort: "high", at: [[4, 15]] as const }];
  const finish = (n: number) =>
    act(() => {
      calls[n]!.handlers.onConversationMeta!({ conversation_id: "c1", title: "ask" });
      calls[n]!.handlers.onDone!(done);
    });
  try {
    await act(() => agent().send("ask @GPT-6\u00a0High", undefined, { modelTags }));
    assert.deepEqual(calls[0]!.req.model_tags, modelTags);
    assert.deepEqual(agent().messages[0]?.modelTags, modelTags);
    await finish(0);
    await act(() => agent().editAndResend(0, "ask @GPT-6\u00a0High again", modelTags));
    assert.deepEqual(calls[1]!.req.model_tags, modelTags);
    await act(() => agent().retry());
    assert.deepEqual(calls[2]!.req.model_tags, modelTags);
    await finish(2);
    const low = [{ ...gpt, effort: "low", at: [[4, 14]] as const }];
    await act(() => agent().editAndResend(0, "ask @GPT-6\u00a0Low again", low));
    assert.deepEqual(calls[3]!.req.model_tags, low);
  } finally {
    await unmount();
  }
});

test("a send and an edit that trim the message move its tags with the text", async () => {
  const { agent, calls, act, unmount } = await mount();
  const tag = { value: "codex-cli/gpt", label: "GPT-6 · Codex" };
  const spaced = [{ ...tag, at: [[6, 12]] as const }];
  const sent = [{ ...tag, at: [[4, 10]] }];
  try {
    await act(() => agent().send("  ask @GPT-6 ", undefined, { modelTags: spaced }));
    assert.deepEqual(calls[0]!.req.model_tags, sent);
    await act(() => {
      calls[0]!.handlers.onConversationMeta!({ conversation_id: "c1", title: "ask" });
      calls[0]!.handlers.onDone!(done);
    });
    await act(() => agent().editAndResend(0, " \nask @GPT-6 again", spaced));
    assert.deepEqual(calls[1]!.req.model_tags, sent);
  } finally {
    await unmount();
  }
});

test("an edit that records no tag sends none, whatever its text says", async () => {
  const { agent, calls, act, unmount } = await mount();
  try {
    await act(() => agent().send("Start the plan with @GPT-6"));
    await act(() => {
      calls[0]!.handlers.onConversationMeta!({ conversation_id: "c1", title: "ask" });
      calls[0]!.handlers.onDone!(done);
    });
    await act(() => agent().editAndResend(0, "Start the plan with @GPT-6 now"));
    assert.equal("model_tags" in calls[1]!.req, false);
  } finally {
    await unmount();
  }
});

test("an edit with its own tags, files and settings sends those in place of the old ones", async () => {
  const { agent, calls, act, unmount } = await mount();
  const old = [{ value: "codex-cli/gpt", label: "GPT-6 · Codex" }];
  const next = [{ value: "claude-cli/opus", label: "Opus · Claude", at: [[4, 9]] as [number, number][] }];
  const shot = { id: "m-1", name: "a.png", kind: "image" as const, url: "" };
  const other = { ...shot, id: "m-2", name: "b.png" };
  try {
    await act(() => agent().send("first", undefined, { modelTags: old, media: [shot] }));
    await act(() => {
      calls[0]!.handlers.onConversationMeta!({ conversation_id: "c1", title: "first" });
      calls[0]!.handlers.onDone!(done);
    });
    await act(() =>
      agent().editAndResend(0, "ask @Opus", next, {
        media: [other],
        override: { job_name: "from the edit" },
      }),
    );
    assert.deepEqual(calls[1]!.req.model_tags, next);
    assert.deepEqual(calls[1]!.req.media_ids, ["m-2"]);
    assert.equal(calls[1]!.req.wizard_state?.job_name, "from the edit");
    await act(() => calls[1]!.handlers.onDone!(done));
    // The user removed the tag and the text, and kept a file.
    await act(() => agent().editAndResend(0, "", undefined, { media: [other] }));
    assert.equal(calls.length, 3);
    assert.equal("model_tags" in calls[2]!.req, false);
    assert.deepEqual(calls[2]!.req.media_ids, ["m-2"]);
    await act(() => calls[2]!.handlers.onDone!(done));
    // The user removed the last file, so the old message's file does not come back.
    await act(() => agent().editAndResend(0, "no file", undefined, { media: undefined }));
    assert.equal(calls[3]!.req.media_ids, undefined);
  } finally {
    await unmount();
  }
});

test("an edit that uploads a dataset drops the wizard's library dataset, and later turns keep the upload", async () => {
  const library = {
    source_dataset_id: "lib-1",
    input_fields: ["old"],
    expected_field: "old",
    columns_configured: true,
  };
  const { agent, calls, act, unmount } = await mount(library);
  const wizard = (n: number) => calls[n]!.req.wizard_state as Record<string, unknown>;
  try {
    await act(() => agent().send("first"));
    await act(() => calls[0]!.handlers.onDone!(done));
    assert.equal(wizard(0).source_dataset_id, "lib-1");
    // The override that the dataset card gives for an upload.
    await act(() =>
      agent().editAndResend(0, "use it", undefined, {
        override: {
          staged_dataset_id: "up-1",
          source_dataset_id: undefined,
          dataset_ready: true,
          dataset_columns: ["q", "a"],
          input_fields: undefined,
          expected_field: undefined,
          columns_configured: undefined,
        },
      }),
    );
    assert.equal(wizard(1).staged_dataset_id, "up-1");
    for (const field of Object.keys(library)) {
      assert.equal(wizard(1)[field], undefined, `the edit still sends the old ${field}`);
    }
    await act(() => calls[1]!.handlers.onDone!(done));
    await act(() => agent().send("next"));
    assert.equal(wizard(2).staged_dataset_id, "up-1");
    assert.deepEqual(wizard(2).dataset_columns, ["q", "a"]);
  } finally {
    await unmount();
  }
});

test("a first edit in a chat loaded from history leaves the state that a first send leaves", async () => {
  const up = (id: string) => ({ staged_dataset_id: id, source_dataset_id: undefined, dataset_ready: true });
  const media = [{ id: "m1", name: "shot.png", kind: "image" as const, url: "/i" }];
  // Each path sends d1 in chat A, d2 in chat B, then a follow-up and a retry of it in A.
  const run = async (first: (agent: Agent) => void) => {
    const wizard: Record<string, unknown> = {};
    const { agent, calls, act, unmount } = await mount(wizard);
    try {
      await act(() => agent().openConversation("A", said("one", "reply")));
      await act(() => first(agent()));
      wizard.staged_dataset_id = "d1";
      await act(() => agent().openConversation("B", []));
      await act(() => void agent().send("other", up("d2")));
      wizard.staged_dataset_id = "d2";
      await act(() => void agent().activateConversation("A"));
      await act(() => calls[0]!.handlers.onDone!(done));
      await act(() => void agent().send("again"));
      await act(() => calls[2]!.handlers.onDone!(done));
      await act(() => agent().retry());
      assert.equal(calls.length, 4);
      const ids = calls.map((c) => (c.req.wizard_state as Record<string, unknown>).staged_dataset_id);
      // The history before the first turn differs by design, and each turn has its own steer key.
      const later = calls.slice(2).map(({ req }) => ({ ...req, chat_history: null, steer_key: null }));
      return { ids, later };
    } finally {
      await unmount();
    }
  };
  const tags = [{ value: "codex-cli/gpt", label: "GPT-6 · Codex", at: [[4, 10]] as const }];
  const sent = await run((agent) => void agent.send("ask @GPT-6", up("d1"), { media, modelTags: tags }));
  const edited = await run((agent) => void agent.editAndResend(0, "ask @GPT-6", tags, { media, override: up("d1") }));
  assert.deepEqual(sent.ids, ["d1", "d2", "d1", "d1"]);
  assert.deepEqual(edited, sent);
});

test("a turn with no tagged models sends none, whatever its text says", async () => {
  const { agent, calls, act, unmount } = await mount();
  try {
    await act(() => agent().send("ask @GPT-6"));
    assert.equal("model_tags" in calls[0]!.req, false);
  } finally {
    await unmount();
  }
});

test("a tagged message that a scheduled run refused keeps its tags when it goes again", async () => {
  const { agent, calls, act, unmount } = await mount();
  const modelTags = [{ value: "codex-cli/gpt", label: "GPT-6 · Codex", at: [[4, 10]] as const }];
  try {
    await act(() => agent().send("ask @GPT-6", undefined, { modelTags }));
    await act(() => calls[0]!.handlers.onError!("A scheduled run works.", "agent.schedule.running"));
    await act(() => agent().retry());
    assert.equal(calls[1]!.req.user_message, "ask @GPT-6");
    assert.deepEqual(calls[1]!.req.model_tags, modelTags);
  } finally {
    await unmount();
  }
});

test("a refused message keeps its model parts and takes the late picks when it goes again", async () => {
  const { agent, calls, act, unmount } = await mount();
  const modelTags = [{ value: "codex-cli/gpt", label: "GPT-6 · Codex", at: [[10, 16]] as const }];
  const states = { q1: { answers: [{ picks: [], other: "Hide it" }], step: 0 } };
  const withPicks = (message: Message) => withLatePicks(agent().lateInputs, states, message, "Choose");
  try {
    await act(() => agent().send("fix it"));
    await act(() => calls[0]!.handlers.onUserInputRequest!(lateQuestion));
    await act(() => {
      calls[0]!.handlers.onDone!(done);
      calls[0]!.close();
    });
    // The message quotes the agent's "$lint", and it goes with no picks, so the card stays.
    await act(() => agent().send({ text: "/ask $lint @GPT-6", modelParts: [[5, 10]] }, undefined, { modelTags: [] }));
    await act(() => calls[1]!.handlers.onError!("A scheduled run works.", "agent.schedule.running"));
    await act(() => agent().retry(false, withPicks));
    assert.equal(marked(calls[2]), "/ask ⟦$lint⟧ @GPT-6");
    assert.deepEqual(agent().lateInputs, [lateQuestion]);
    await act(() => calls[2]!.handlers.onError!("A scheduled run works.", "agent.schedule.running"));
    await act(() => agent().send(withPicks({ text: "ask $lint @GPT-6", modelParts: [[4, 9]] }), undefined, { modelTags }));
    assert.deepEqual(agent().lateInputs, []);
  } finally {
    await unmount();
  }
});

test("an open chat shows a scheduled run's messages after one read, also when no list read saw it run", async () => {
  const chat = await savedChat();
  try {
    await chat.finish(await chat.send("one"), chat.plainReply());
    await chat.poll();
    const { messages } = chat.server;
    chat.server.messages = [
      ...messages,
      { role: "user", content: "Check the build.", scheduled: { title: "Build" } },
    ] as Agent["messages"];
    chat.server.now++;
    chat.plainReply();
    for (let i = 0; i < 4; i++) await chat.poll();
    assert.deepEqual(
      chat.agent().messages.slice(-2).map((m) => [m.role, m.content, m.scheduled?.title]),
      [["user", "Check the build.", "Build"], ["assistant", "hi", undefined]],
    );
    assert.equal(chat.server.reads, 1);
  } finally {
    await chat.unmount();
  }
});

for (const how of ["send", "hidden send", "retry of a saved message"] as const) {
  test(`a ${how} that a scheduled run refused gets the run's reply, and Retry sends all of it`, async () => {
    const chat = await savedChat();
    const calls = (globalThis as unknown as { agentTestCalls: Call[] }).agentTestCalls;
    try {
      await chat.finish(await chat.send("one"), chat.plainReply());
      await chat.poll();
      chat.server.messages = [
        ...chat.server.messages,
        { role: "user", content: "Check the build.", scheduled: { title: "Build" } },
      ] as Agent["messages"];
      chat.server.now++;
      const saved = how === "retry of a saved message";
      await chat.act(() =>
        saved
          ? chat.agent().retry()
          : chat.agent().send("What did it find?", undefined, { hidden: how === "hidden send" }),
      );
      const refused = calls.at(-1)!;
      await chat.act(() => {
        refused.handlers.onError!("A scheduled run works.", "agent.schedule.running");
        refused.close();
      });
      // One read shows the run's prompt, and the next one its reply.
      for (let i = 0; i < 3; i++) await chat.poll();
      chat.plainReply();
      for (let i = 0; i < 3; i++) await chat.poll();
      const run = [["user", "one"], ["assistant", "hi"], ["user", "Check the build."], ["assistant", "hi"]];
      const shown = chat.agent().messages.map((m) => [m.role, m.content]);
      if (saved) {
        // The saved chat holds the message, so nothing is left to send again.
        assert.deepEqual(shown, run);
        assert.deepEqual([chat.agent().status, chat.agent().error], ["idle", null]);
        return;
      }
      assert.deepEqual(shown, [...run, ["user", "What did it find?"]]);
      assert.ok(chat.agent().error);
      await chat.act(() => chat.agent().retry());
      const { req } = calls.at(-1)!;
      assert.notEqual(calls.at(-1), refused);
      assert.equal(req.user_message, "What did it find?");
      assert.deepEqual(
        (req.chat_history as { role: string; content: string }[]).map((m) => [m.role, m.content]),
        run,
      );
    } finally {
      await chat.unmount();
    }
  });
}

type Saved = Agent["messages"][number];
/** What the user does before the refused text is sent again, and the user's texts that the server then holds. */
const GUARDED: Record<
  string,
  {
    act: (tab: GuardedTab) => Promise<void>;
    saved: string[];
    /** The user's texts on view after a refusal, when an edit still has to replace its message. */
    shown?: string[];
    seen?: true;
  }
> = {
  send: { act: (t) => t.say("AAA"), saved: ["one", "two", "AAA"] },
  "send with a file": {
    act: (t) => t.say("AAA", { media: [FILE] }),
    saved: ["one", "two", "AAA"],
  },
  "two sends": {
    act: async (t) => {
      await t.say("AAA");
      await t.say("BBB");
    },
    saved: ["one", "two", "AAA", "BBB"],
  },
  "two sends while the chat cannot reload": {
    act: async (t) => {
      t.chat.server.offline = true;
      await t.say("AAA");
      t.chat.server.offline = false;
      await t.say("BBB");
    },
    saved: ["one", "two", "AAA", "BBB"],
  },
  "a hidden send, then a send": {
    act: async (t) => {
      await t.say("Kickoff", { hidden: true });
      await t.say("BBB");
    },
    saved: ["one", "two", "Kickoff", "BBB"],
  },
  "queued message": {
    act: async (t) => {
      // The run starts in the moment between the turn's end and the queued send.
      const run = t.runNow;
      t.runNow = false;
      await t.chat.act(() => t.chat.agent().send("three"));
      await t.chat.act(() => t.chat.agent().midTurn.queue("QQQ"));
      await t.serve();
      t.runNow = run;
      await t.serve();
    },
    saved: ["one", "two", "three", "QQQ"],
  },
  edit: {
    act: (t) => t.edit("two", "two!"),
    saved: ["one", "two!"],
    shown: ["one", "two", "two!"],
  },
  "edit, then a send": {
    act: async (t) => {
      t.chat.server.offline = true;
      await t.edit("two", "two!");
      t.chat.server.offline = false;
      await t.say("NEW");
    },
    saved: ["one", "two!", "NEW"],
    shown: ["one", "two", "two!", "NEW"],
  },
  "edit of the refused message": {
    act: async (t) => {
      await t.say("AAA");
      await t.edit("AAA", "AAA!");
    },
    saved: ["one", "two", "AAA!"],
  },
  "edit that deletes later messages": {
    act: (t) => t.edit("one", "two"),
    saved: ["two"],
    shown: ["one", "two", "two"],
  },
  "try again": { act: (t) => t.again(), saved: ["one", "two"] },
  "try again on a message with a compaction and a run on view": {
    act: async (t) => {
      t.compact("two");
      await t.chat.open();
      await t.again();
    },
    saved: ["one", "two"],
    seen: true,
  },
  "edit of a message with a compaction, then a send": {
    act: async (t) => {
      t.compact("two");
      await t.chat.open();
      await t.edit("two", "two!");
      await t.say("NEW");
    },
    saved: ["one", "two!", "NEW"],
    seen: true,
  },
  "send after another tab's message": {
    act: async (t) => {
      t.store({ role: "user", content: "Other tab" }, { role: "assistant", content: "hi" });
      await t.say("AAA");
    },
    saved: ["one", "two", "Other tab", "AAA"],
  },
};
const FILE = { id: "f1", name: "a.png", kind: "image" } as unknown as NonNullable<Saved["media"]>[number];

/** A tab on a chat whose server saves ids and refuses a view older than the latest run, as the backend does. */
async function guardedTab(runNow: boolean, view?: (agent: Agent) => React.ReactNode) {
  const chat = await savedChat(view);
  const calls = (globalThis as unknown as { agentTestCalls: Call[] }).agentTestCalls;
  const { server } = chat;
  let nextId = 1;
  let served = 0;
  const tab = {
    chat,
    /** Whether a scheduled run is stored just before the next turn reaches the server. */
    runNow,
    refusals: 0,
    requests: calls,
    store: (...messages: Partial<Saved>[]) => {
      server.messages = [...server.messages, ...messages.map((m) => ({ ...m, id: nextId++ }) as Saved)];
      server.now++;
    },
    run: () =>
      tab.store(
        { role: "user", content: "Check the build.", scheduled: { title: "Build" } },
        { role: "assistant", content: "Run report." },
      ),
    compact: (text: string) => {
      server.messages = server.messages.map((m) =>
        m.content === text ? ({ ...m, compaction: { summary: "Sum." } } as unknown as Saved) : m,
      );
    },
    /** Answer the latest request. */
    serve: async () => {
      assert.equal(calls.length, served + 1, "one request waits");
      const call = calls[served++]!;
      if (tab.runNow) tab.run();
      tab.runNow = false;
      const { req } = call as unknown as { req: Record<string, unknown> };
      const latestRun = server.messages.findLast((m) => m.scheduled)?.id ?? 0;
      const named = (req.chat_history as { id?: number }[]).map((m) => m.id ?? 0);
      const shown = (req.seen_message_id as number | undefined) ?? Math.max(0, ...named);
      // The reply's id follows the prompt's id.
      if (latestRun && latestRun + 1 > shown) {
        tab.refusals++;
        await chat.act(() => {
          call.handlers.onError!("A scheduled run works.", "agent.schedule.running");
          call.close();
        });
        return;
      }
      const updated_from = time(server.now);
      const users = server.messages.filter((m) => m.role === "user");
      let from: Saved | undefined;
      if (req.edit_user_text !== undefined) {
        from = users.filter((m) => m.content === req.edit_user_text)[(req.edit_user_occurrence as number) ?? 0];
      } else if (req.regenerate && users.at(-1)?.content === req.user_message) from = users.at(-1);
      if (from) server.messages = server.messages.slice(0, server.messages.indexOf(from));
      const user_message_id = nextId;
      const ids = (req.media_ids as string[] | undefined) ?? [];
      assert.ok(ids.length <= 20, "the server takes 20 files");
      const media = ids.length ? { media: ids.map((id) => ({ ...FILE, id })) } : {};
      tab.store({ role: "user", content: req.user_message as string, ...media });
      await chat.act(() =>
        call.handlers.onConversationMeta!({
          conversation_id: "c1",
          title: "t",
          user_message_id,
          updated_from,
          updated_at: time(server.now),
        } as never),
      );
      const before = time(server.now);
      tab.store({ role: "assistant", content: "hi" });
      await chat.finish(call, { updated_from: before, updated_at: time(server.now) });
    },
    /** End the request that waits with an error, by default a network error. */
    fail: async (message = "network", code?: string) => {
      const call = calls[served++]!;
      await chat.act(() => {
        call.handlers.onError!(message, code);
        call.close();
      });
    },
    /** Answer the request that waits, and each one that the chat's queue sends after it. */
    serveAll: async () => {
      do await tab.serve();
      while (calls.length > served);
    },
    say: async (text: string, options?: { hidden?: boolean; media?: Saved["media"] }) => {
      await chat.act(() => chat.agent().send(text, undefined, options));
      await tab.serveAll();
    },
    edit: async (text: string, next: string) => {
      const at = chat.agent().messages.findLastIndex((m) => m.role === "user" && m.content === text);
      await chat.act(() => chat.agent().editAndResend(at, next));
      await tab.serveAll();
    },
    again: async () => {
      await chat.act(() => chat.agent().retry());
      await tab.serveAll();
    },
  };
  return tab;
}
type GuardedTab = Awaited<ReturnType<typeof guardedTab>>;

for (const [how, { act, saved, shown = saved, seen }] of Object.entries(GUARDED)) {
  for (const run of [false, true]) {
    test(`${how} ${run ? "with" : "without"} a scheduled run in between loses nothing and sends nothing twice`, async () => {
      const tab = await guardedTab(run && !seen);
      const { chat } = tab;
      const texts = (messages: Saved[]) =>
        messages.filter((m) => m.role === "user" && !m.scheduled).map((m) => m.content);
      try {
        tab.store({ role: "user", content: "one" }, { role: "assistant", content: "hi" });
        if (run && seen) tab.run();
        tab.store({ role: "user", content: "two" }, { role: "assistant", content: "hi" });
        await chat.open();
        await act(tab);
        assert.equal(tab.refusals > 0, run && !seen);
        for (let i = 0; i < 2; i++) await chat.poll();
        if (chat.agent().error) {
          // The chat shows the run, and each refused text after it.
          const tray = chat.agent().midTurn.queued.map((m) => m.text);
          assert.deepEqual([...texts(chat.agent().messages), ...tray], shown);
          assert.equal(chat.agent().messages.at(-2)?.content, "Run report.");
          const { refusals } = tab;
          await tab.again();
          assert.equal(tab.refusals, refusals, "the next send works");
        }
        for (let i = 0; i < 2; i++) await chat.poll();
        assert.equal(chat.agent().error, null);
        assert.deepEqual(texts(chat.server.messages), saved);
        assert.deepEqual(texts(chat.agent().messages), saved);
        // An edit of an earlier message replaces all that follows it, also the run that is now on view.
        assert.equal(chat.server.messages.filter((m) => m.scheduled).length, run && shown === saved ? 1 : 0);
        assert.equal(chat.server.messages.some((m) => m.media), how === "send with a file");
      } finally {
        await chat.unmount();
      }
    });
  }
}

const FILES = Array.from({ length: 20 }, (_, i) => ({ ...FILE, id: `f${i}`, name: `${i}.png` }));
/** The refused message under test: how the user sends it, and the request that must carry it. */
const REFUSED: Record<string, { act: (t: GuardedTab) => Promise<void>; text: string; files?: number; edits?: string }> = {
  message: { act: (t) => t.say("MMM"), text: "MMM" },
  "/command": { act: (t) => t.say("/review now"), text: "/review now" },
  "message with 20 files": { act: (t) => t.say("MMM", { media: FILES }), text: "MMM", files: 20 },
  "edit of an earlier message": { act: (t) => t.edit("two", "two!"), text: "two!", edits: "two" },
};

for (const [what, { act, text, files = 0, edits }] of Object.entries(REFUSED)) {
  for (const waiting of [0, 1, 2]) {
    for (const next of ["Retry", "Edit", "new send", "reload"]) {
      test(`refused ${what}, ${waiting} unsent before it, then ${next}: each goes alone, once and in order`, async () => {
        const tab = await guardedTab(true);
        const { chat } = tab;
        const plain = (content: string) => ({ text: content, files: 0, edits: undefined as string | undefined });
        const expected = [
          ...["U1", "U2"].slice(0, waiting).map(plain),
          { text, files, edits },
        ];
        // An edit cuts the chat, so it goes before the messages that wait.
        if (edits) expected.unshift(expected.pop()!);
        const onView = () => [
          ...chat.agent().messages.filter((m) => m.role === "user" && m.unsent).map((m) => m.content),
          ...chat.agent().midTurn.queued.map((m) => m.text),
        ];
        try {
          tab.store({ role: "user", content: "one" }, { role: "assistant", content: "hi" });
          tab.store({ role: "user", content: "two" }, { role: "assistant", content: "hi" });
          await chat.open();
          for (const before of ["U1", "U2"].slice(0, waiting)) {
            await tab.say(before);
            // The chat shows the last run by now, so another one must refuse the next turn.
            tab.runNow = true;
          }
          await act(tab);
          for (let i = 0; i < 2; i++) await chat.poll();
          assert.deepEqual(onView(), expected.map((m) => m.text));
          if (next === "reload") {
            // A second run refuses the first Retry, and the chat loads again. Only the user starts a turn.
            tab.runNow = true;
            await tab.again();
            const { length } = tab.requests;
            for (let i = 0; i < 3; i++) await chat.poll();
            assert.equal(tab.requests.length, length, "a load starts no turn");
            assert.deepEqual(onView(), expected.map((m) => m.text));
          }
          const from = tab.requests.length;
          const { refusals } = tab;
          if (next === "Edit") {
            const [first] = expected;
            await tab.edit(first!.text, `${first!.text}?`);
            expected[0] = { ...first!, text: `${first!.text}?` };
          } else if (next === "new send") {
            await tab.say("NEW");
            expected.push(plain("NEW"));
          } else await tab.again();
          assert.equal(tab.refusals, refusals);
          assert.deepEqual(
            tab.requests.slice(from).map(({ req }) => ({
              text: req.user_message,
              files: (req.media_ids as string[] | undefined)?.length ?? 0,
              edits: req.edit_user_text,
            })),
            expected,
          );
          for (let i = 0; i < 2; i++) await chat.poll();
          const saved = [...(edits ? ["one"] : ["one", "two"]), ...expected.map((m) => m.text)];
          const texts = (messages: Saved[]) =>
            messages.filter((m) => m.role === "user" && !m.scheduled).map((m) => m.content);
          assert.deepEqual(texts(chat.server.messages), saved);
          assert.deepEqual(texts(chat.agent().messages), saved);
          assert.deepEqual([chat.agent().error, chat.agent().midTurn.queued.length], [null, 0]);
        } finally {
          await chat.unmount();
        }
      });
    }
  }
}

/** How the resend of a refused message ends, and what the user does next. `sent` is each request after that resend. */
const HOLD_EXITS: Record<
  string,
  { act: (t: GuardedTab, fail: () => Promise<void>) => Promise<void>; sent: string[]; visibleSent?: string[] }
> = {
  "the resend works": { act: (t) => t.serveAll(), sent: ["WAITS"] },
  "refused again, then Retry": {
    act: async (t) => {
      t.runNow = true;
      await t.serveAll();
      for (let i = 0; i < 2; i++) await t.chat.poll();
      await t.again();
    },
    sent: ["AAA", "WAITS"],
  },
  "network error, then Retry": {
    act: async (t, fail) => {
      await fail();
      await t.again();
    },
    sent: ["AAA", "WAITS"],
  },
  "two network errors, then Retry": {
    act: async (t, fail) => {
      await fail();
      await t.chat.act(() => t.chat.agent().retry());
      await fail();
      await t.again();
    },
    sent: ["AAA", "AAA", "WAITS"],
  },
  // The tray shows a visible message, so it waits there for the user.
  "network error, then a new send": {
    act: async (t, fail) => {
      await fail();
      await t.say("NEXT");
    },
    sent: ["NEXT", "WAITS"],
    visibleSent: ["NEXT"],
  },
  "network error, then an edit": {
    act: async (t, fail) => {
      await fail();
      await t.edit("AAA", "AAA!");
    },
    sent: ["AAA!", "WAITS"],
    visibleSent: ["AAA!"],
  },
  Stop: {
    act: async (t, fail) => {
      await t.chat.act(() => t.chat.agent().stop());
      await fail();
    },
    sent: [],
  },
  "Stop, then a new send": {
    act: async (t, fail) => {
      await t.chat.act(() => t.chat.agent().stop());
      await fail();
      await t.say("NEXT");
    },
    sent: ["NEXT", "WAITS"],
    visibleSent: ["NEXT"],
  },
  "Stop, then Retry": {
    act: async (t, fail) => {
      await t.chat.act(() => t.chat.agent().stop());
      await fail();
      await t.again();
    },
    sent: ["AAA", "WAITS"],
    visibleSent: ["AAA"],
  },
  "the chat is deleted": {
    act: async (t, fail) => {
      await t.chat.act(() => t.chat.agent().discardConversation("c1"));
      await fail();
    },
    sent: [],
  },
  "network error, another chat and back, then Retry": {
    act: async (t, fail) => {
      await fail();
      await t.chat.act(() => t.chat.agent().newSession());
      await t.chat.act(() => t.chat.agent().activateConversation("c1"));
      await t.again();
    },
    sent: ["AAA", "WAITS"],
  },
  "another chat while the resend works": {
    act: async (t) => {
      await t.chat.act(() => t.chat.agent().newSession());
      await t.serveAll();
      await t.chat.act(() => t.chat.agent().activateConversation("c1"));
    },
    sent: ["WAITS"],
  },
};

for (const [how, { act, sent, visibleSent = sent }] of Object.entries(HOLD_EXITS)) {
  for (const hidden of [true, false]) {
    test(`a ${hidden ? "hidden" : "visible"} request behind a refused message: ${how}`, async () => {
      const tab = await guardedTab(true);
      const { chat } = tab;
      const requests = (from: number) => tab.requests.slice(from).map(({ req }) => req.user_message);
      try {
        tab.store({ role: "user", content: "one" }, { role: "assistant", content: "hi" });
        await chat.open();
        await tab.say("AAA");
        for (let i = 0; i < 2; i++) await chat.poll();
        await chat.act(() => chat.agent().send("WAITS", undefined, { hidden }));
        const from = tab.requests.length;
        assert.equal(tab.requests.at(-1)!.req.user_message, "AAA");
        await act(tab, tab.fail);
        for (let i = 0; i < 2; i++) await chat.poll();
        const expected = hidden ? sent : visibleSent;
        assert.deepEqual(requests(from), expected);
        // The user can always see what is still held.
        const held = !expected.includes("WAITS") && how !== "the chat is deleted";
        const { queued, paused } = chat.agent().midTurn;
        assert.deepEqual([queued.map((m) => m.text), paused], [held && !hidden ? ["WAITS"] : [], held]);
        if (held || how === "the chat is deleted") return;
        // Nothing holds a later follow-up.
        await chat.act(() => chat.agent().send("LAST"));
        await chat.act(() => chat.agent().midTurn.queue("QQQ"));
        await tab.serveAll();
        assert.deepEqual(requests(from), [...expected, "LAST", "QQQ"]);
      } finally {
        await chat.unmount();
      }
    });
  }
}

/** What the user does after a capacity failure held WAITS. `sent` is each request after that failure. */
const CAPACITY_EXITS: Record<
  string,
  { act: (t: GuardedTab, wait: (seconds: number) => Promise<void>, click: () => Promise<void>) => Promise<void>; sent: string[] }
> = {
  "a click on the countdown": {
    act: async (t, _wait, click) => {
      await click();
      await t.serveAll();
    },
    sent: ["AAA", "WAITS"],
  },
  "the automatic retry works": {
    act: async (t, wait) => {
      await wait(10);
      await t.serveAll();
    },
    sent: ["AAA"],
  },
  "the automatic retry works, then a new send": {
    act: async (t, wait) => {
      await wait(10);
      await t.serveAll();
      await t.say("NEXT");
    },
    sent: ["AAA", "NEXT", "WAITS"],
  },
  "the automatic retry works, then a send from the tray": {
    act: async (t, wait) => {
      await wait(10);
      await t.serveAll();
      const { midTurn } = t.chat.agent();
      await t.chat.act(() => midTurn.promote(midTurn.queued[0]!.id));
      await t.serveAll();
    },
    sent: ["AAA", "WAITS"],
  },
  "two automatic retries": {
    act: async (t, wait) => {
      await wait(10);
      await t.fail("busy", "capacity");
      await wait(30);
      await t.serveAll();
    },
    sent: ["AAA", "AAA"],
  },
  "the automatic retry fails, then a click": {
    act: async (t, wait, click) => {
      await wait(10);
      await t.fail("busy", "capacity");
      await click();
      await t.serveAll();
    },
    sent: ["AAA", "AAA", "WAITS"],
  },
  "each automatic retry fails, then a click on the plain button": {
    act: async (t, wait, click) => {
      for (const seconds of [10, 30, 120, 300]) {
        await wait(seconds);
        await t.fail("busy", "capacity");
      }
      await wait(600);
      await click();
      await t.serveAll();
    },
    sent: ["AAA", "AAA", "AAA", "AAA", "AAA", "WAITS"],
  },
};

for (const [how, { act, sent }] of Object.entries(CAPACITY_EXITS)) {
  test(`a message that waits behind a capacity failure: ${how}`, async () => {
    const tab = await guardedTab(false, await panelBanner());
    const { chat } = tab;
    mock.timers.enable({ apis: ["setInterval", "Date"], now: Date.now() });
    // The button uses window timers; jsdom has its own, so route them to the mocked ones.
    Object.assign(window, {
      setInterval: (fn: () => void, ms: number) => setInterval(fn, ms),
      clearInterval: (id: ReturnType<typeof setInterval>) => clearInterval(id),
    });
    const wait = (seconds: number) => chat.act(() => mock.timers.tick(seconds * 1000));
    const click = () => chat.act(() => document.querySelector("button")!.click());
    try {
      await chat.act(() => chat.agent().send("AAA"));
      await chat.act(() => chat.agent().midTurn.queue("WAITS"));
      await tab.fail("busy", "capacity");
      const from = tab.requests.length;
      const tray = () => [chat.agent().midTurn.queued.map((m) => m.text), chat.agent().midTurn.paused];
      assert.deepEqual(tray(), [["WAITS"], true]);
      await act(tab, wait, click);
      assert.deepEqual(tab.requests.slice(from).map(({ req }) => req.user_message), sent);
      assert.deepEqual(tray(), sent.includes("WAITS") ? [[], false] : [["WAITS"], true]);
      assert.equal(chat.agent().error, null);
    } finally {
      await chat.unmount();
      mock.timers.reset();
    }
  });
}
test("a background chat's tool names go to that chat, not to the one on screen", async () => {
  const { knownTools } = await import("../lib/known-tools.ts");
  const { agent, calls, act, unmount } = await mount();
  try {
    await act(() => void agent().send("one"));
    await act(() => calls[0]!.handlers.onConversationMeta!({ conversation_id: "names-1", title: "one" }));
    await act(() => agent().newSession());
    await act(() => void agent().send("two"));
    // No id yet: the names have no chat to go to.
    await act(() => calls[1]!.handlers.onToolNames!(["too_early"]));
    await act(() => calls[1]!.handlers.onConversationMeta!({ conversation_id: "names-2", title: "two" }));
    await act(() => calls[0]!.handlers.onToolNames!(["tool_one"]));
    await act(() => calls[1]!.handlers.onToolNames!(["tool_two"]));
    assert.equal(agent().conversationId, "names-2");
    assert.deepEqual([...knownTools("names-1").keys()], ["tool_one"]);
    assert.deepEqual([...knownTools("names-2").keys()], ["tool_two"]);
  } finally {
    await unmount();
  }
});

// --- Detached turns of the web app (SKY-1714) ---

const { noteRunningTurn } = await import("../lib/stream-events.ts");

type HostedGlobals = {
  hostedWeb?: boolean;
  turnStops?: unknown[][];
  steers?: unknown[][];
  savedDetail?: unknown;
  savedMissing?: boolean;
  loadGate?: Promise<void>;
};
const hosted = globalThis as HostedGlobals;

/** A saved chat whose turn 7 runs, with what the server keeps of it so far. */
const RUNNING = [
  { role: "user", content: "before", id: 5 },
  { role: "assistant", content: "an answer", id: 6 },
  { role: "user", content: "now", id: 7 },
  { role: "assistant", content: "", startSteps: [{ id: "box", state: "done" }] },
  { role: "user", content: "steered", id: 8, steer: true },
] as never[];

/** Mount the hook as the web app, with a fresh record of the stops. */
async function mountHosted() {
  hosted.hostedWeb = true;
  hosted.turnStops = [];
  const mounted = await mount();
  const { agent, act, calls } = mounted;
  return {
    ...mounted,
    texts: () => agent().messages.map((m) => `${m.role}: ${m.content}`),
    /** Open chat c1, whose turn 7 runs, and return the join. */
    open: async (messages = RUNNING) => {
      noteRunningTurn("c1", "7");
      await act(() => agent().openConversation("c1", messages, { savedAt: "2026-01-01T00:00:00Z" }));
      return calls.at(-1)!;
    },
    done: async () => {
      await mounted.unmount();
      for (const key of ["hostedWeb", "turnStops", "steers", "savedDetail", "savedMissing", "loadGate"] as const) delete hosted[key];
      noteRunningTurn("c1", null);
    },
  };
}

const metaOf = (turnId = "7") => ({ conversation_id: "c1", title: "old title", user_message_id: Number(turnId), turn_id: turnId });
const saved = (messages: unknown[]) => ({ id: "c1", title: "Saved", updatedAt: "2026-01-02T00:00:00Z", messages });

test("only the web app detaches its turns, and each message has an id of its own", async () => {
  const { agent, calls, act, done: end } = await mountHosted();
  try {
    await act(() => agent().send("one"));
    await act(() => calls[0]!.handlers.onDone!(done));
    await act(() => agent().send("two"));
    const [one, two] = calls.map(({ req }) => req);
    assert.equal(one!.detach, true);
    assert.match(String(one!.client_turn_id), /^[A-Za-z0-9_-]{16,64}$/);
    assert.equal(one!.steer_key, one!.client_turn_id);
    assert.notEqual(one!.client_turn_id, two!.client_turn_id);
  } finally {
    await end();
  }
  const local = await mount();
  try {
    await local.act(() => local.agent().send("one"));
    assert.ok(!("detach" in local.calls[0]!.req) && !("client_turn_id" in local.calls[0]!.req));
    // The Mac app joins a turn that its server names: one that the CLI began can wait for the user's answer.
    noteRunningTurn("c1", "7");
    await local.act(() => local.agent().openConversation("c1", RUNNING));
    assert.deepEqual(local.calls.slice(1).map(({ req }) => req), [{ turnId: "7", conversationId: "c1", steerKey: "turn:7" }]);
  } finally {
    noteRunningTurn("c1", null);
    await local.unmount();
  }
});

test("a chat that opens with a running turn shows it live, with nothing double", async () => {
  const { agent, act, texts, open, turnStarts, done: end } = await mountHosted();
  try {
    const { req, handlers } = await open();
    assert.deepEqual(req, { turnId: "7", conversationId: "c1", steerKey: "turn:7" });
    // The saved chat stays until the server answers.
    assert.equal(agent().status, "idle");
    assert.equal(agent().messages.length, 5);
    await act(() => {
      handlers.onFollow!();
      handlers.onConversationMeta!(metaOf());
      handlers.onMessagePatch!("Look");
      handlers.onSteerApplied!({ ids: ["s1"], text: "steered", message_id: 8 });
      handlers.onMessagePatch!("ing on");
    });
    const live = ["user: before", "assistant: an answer", "user: now", "assistant: Look", "user: steered", "assistant: ing on"];
    assert.deepEqual(texts(), live);
    assert.equal(agent().status, "streaming");
    assert.deepEqual(agent().messages.map((m) => m.id), [5, 6, 7, undefined, 8, undefined]);
    await act(() => handlers.onDone!({ ...done, assistant_message: "Looking on" }));
    assert.deepEqual(texts(), live);
    assert.equal(agent().status, "done");
    assert.deepEqual(turnStarts, [], "this tab started no turn, so its composer's pick says nothing about it");
  } finally {
    await end();
  }
});

test("old events only show, and new ones act", async () => {
  const { act, open, done: end } = await mountHosted();
  const changed: string[] = [];
  const nodeEvent = globalThis.Event;
  try {
    globalThis.Event = (window as unknown as typeof globalThis).Event;
    const { handlers } = await open();
    window.addEventListener("optimizations-changed", () => changed.push("changed"));
    const run = (id: string) => {
      handlers.onToolStart!({ id, tool: "delete_job_optimizations", arguments: {}, reason: "" });
      handlers.onToolEnd!({ id, tool: "delete_job_optimizations", status: "ok", result: {} });
    };
    await act(() => {
      handlers.onFollow!();
      handlers.onReplay!(true);
      run("t1");
    });
    assert.deepEqual(changed, []);
    await act(() => {
      handlers.onReplay!(false);
      run("t2");
    });
    assert.deepEqual(changed, ["changed"]);
  } finally {
    globalThis.Event = nodeEvent;
    await end();
  }
});

test("a turn that the server cannot replay leaves the saved chat as it is, and is not asked for again", async () => {
  const { agent, calls, act, open, done: end } = await mountHosted();
  try {
    const { handlers, close } = await open();
    await act(() => {
      void handlers.onGone!({ hadEvents: false });
      close();
    });
    assert.equal(agent().status, "idle");
    assert.equal(agent().messages.length, 5);
    await act(async () => {
      await agent().reloadConversation("c1", async () => {
        noteRunningTurn("c1", "7");
        return { messages: RUNNING, updatedAt: "2026-01-02T00:00:00Z" };
      });
    });
    assert.equal(calls.length, 1);
  } finally {
    await end();
  }
});

test("a chat on view joins a turn that another tab starts", async () => {
  const { agent, calls, act, done: end } = await mountHosted();
  try {
    await act(() => agent().openConversation("c1", RUNNING.slice(0, 2)));
    assert.equal(calls.length, 0);
    await act(async () => {
      await agent().reloadConversation("c1", async () => {
        noteRunningTurn("c1", "7");
        return { messages: RUNNING.slice(0, 3), updatedAt: "2026-01-02T00:00:00Z" };
      });
    });
    assert.deepEqual(calls.map(({ req }) => req), [{ turnId: "7", conversationId: "c1", steerKey: "turn:7" }]);
  } finally {
    await end();
  }
});

test("a reload of the setup does not ask again for the kickoff that still runs", async () => {
  const { agent, calls, act, open, done: end } = await mountHosted();
  try {
    const kickoff = { role: "user", content: SCREEN_KICKOFF, id: 7, hidden: true };
    const { handlers } = await open([kickoff] as never[]);
    await act(() => assert.equal(agent().send(SCREEN_KICKOFF, undefined, { hidden: true }), true));
    assert.equal(calls.length, 1);
    assert.equal(handlers.signal.aborted, false);
    // The user's own message goes at once.
    await act(() => agent().send("hello"));
    assert.equal(calls[1]!.req.user_message, "hello");
    assert.deepEqual(hosted.turnStops, [], "the kickoff's turn is not this tab's to stop");
  } finally {
    await end();
  }
});

test("a message after the running turn keeps the chat as it is saved", async () => {
  const { agent, calls, open, done: end } = await mountHosted();
  try {
    await open([...RUNNING, { role: "user", content: "newer", id: 9 }] as never[]);
    assert.equal(calls.length, 0);
    assert.equal(agent().messages.length, 6);
  } finally {
    await end();
  }
});

test("a tab that joined a turn stops and steers it by the turn's id", async () => {
  const { agent, act, open, done: end } = await mountHosted();
  try {
    const { handlers } = await open();
    await act(() => handlers.onFollow!());
    await act(() => agent().midTurn.steer!(written("faster")));
    assert.equal(hosted.steers?.at(-1)?.[0], "turn:7");
    await act(() => agent().stop());
    assert.deepEqual(hosted.turnStops, [["turn:7", "local", true]]);
    assert.equal(handlers.signal.aborted, true);
    assert.equal(agent().status, "idle");
  } finally {
    await end();
  }
});

test("a stop before the first event also reaches the server, and a page that closes stops nothing", async () => {
  const { agent, calls, act, done: end } = await mountHosted();
  try {
    await act(() => agent().send("one"));
    await act(() => agent().stop());
    assert.deepEqual(hosted.turnStops, [[calls[0]!.req.client_turn_id, "local", true]]);
    assert.equal(calls[0]!.handlers.signal.aborted, true);
    await act(() => agent().send("two"));
    await act(() => calls[1]!.handlers.onConversationMeta!(metaOf("9")));
    // Another chat on view follows on in the background.
    await act(() => agent().newSession());
    assert.equal(calls[1]!.handlers.signal.aborted, false);
  } finally {
    const stops = hosted.turnStops!;
    await end();
    assert.equal(calls[1]!.handlers.signal.aborted, true);
    assert.equal(stops.length, 1);
  }
});

test("lost events show the saved chat, and the turn goes on from its first event", async () => {
  const { agent, calls, act, texts, done: end } = await mountHosted();
  try {
    await act(() => agent().openConversation("c1", RUNNING.slice(0, 2)));
    await act(() => agent().send("now"));
    await act(() => {
      calls[0]!.handlers.onConversationMeta!(metaOf());
      calls[0]!.handlers.onMessagePatch!("half");
    });
    await act(() => agent().midTurn.queue!(written("later")));
    noteRunningTurn("c1", "7");
    hosted.savedDetail = saved(RUNNING);
    await act(async () => void (await calls[0]!.handlers.onGone!({ hadEvents: true })));
    assert.deepEqual(calls.map(({ req }) => req.turnId), [undefined, "7"], "the waiting message starts no turn");
    assert.equal(agent().status, "streaming");
    assert.deepEqual(texts(), ["user: before", "assistant: an answer", "user: now", "assistant: "]);
    // An event of the old stream comes late.
    await act(() => calls[0]!.handlers.onMessagePatch!("late"));
    // The new log is gone too: the saved chat stays, and nothing asks again or starts the waiting message.
    noteRunningTurn("c1", "7");
    await act(async () => void (await calls[1]!.handlers.onGone!({ hadEvents: false })));
    assert.equal(agent().status, "idle");
    assert.equal(agent().messages.length, 5);
    assert.equal(calls.length, 2);
  } finally {
    await end();
  }
});

test("a repeated first message of a new chat takes the chat that the server already made", async () => {
  const { agent, calls, act, done: end } = await mountHosted();
  try {
    await act(() => agent().send("now"));
    hosted.savedDetail = saved([{ role: "user", content: "now", id: 7 }, { role: "assistant", content: "ready", id: 8 }]);
    await act(async () => void (await calls[0]!.handlers.onGone!({ hadEvents: false, conversationId: "c1" })));
    assert.equal(agent().conversationId, "c1");
    assert.equal(agent().messages.at(-1)!.content, "ready");
    assert.equal(agent().status, "idle");
  } finally {
    await end();
  }
});

test("a stop or a new message during the read of the saved chat wins", async () => {
  const { agent, calls, act, texts, done: end } = await mountHosted();
  try {
    for (const next of ["stop", "send"] as const) {
      let answer = () => {};
      await act(() => agent().openConversation("c1", RUNNING.slice(0, 2)));
      await act(() => agent().send("now"));
      const { handlers } = calls.at(-1)!;
      await act(() => handlers.onConversationMeta!(metaOf()));
      hosted.loadGate = new Promise((resolve) => (answer = resolve));
      hosted.savedDetail = saved([{ role: "user", content: "stale" }]);
      let gone: unknown;
      await act(() => void (gone = handlers.onGone!({ hadEvents: true })));
      await act(() => agent().stop());
      if (next === "send") await act(() => agent().send("again"));
      const shown = texts();
      await act(async () => {
        answer();
        await gone;
      });
      assert.deepEqual(texts(), shown);
      assert.equal(agent().status, next === "send" ? "streaming" : "idle");
      delete hosted.loadGate;
    }
  } finally {
    await end();
  }
});

test("a retry after a lost connection takes the first turn and pays for no second one", async () => {
  const { agent, calls, act, texts, done: end } = await mountHosted();
  const lose = (call: Call) => act(() => call.handlers.onError!("lost", "connection_lost"));
  try {
    // No answer at all: the same message goes with the same id.
    await act(() => agent().send("now"));
    await lose(calls[0]!);
    await act(() => agent().retry());
    assert.equal(calls[1]!.req.client_turn_id, calls[0]!.req.client_turn_id);
    assert.equal(calls[1]!.req.steer_key, calls[0]!.req.steer_key);
    // The server named the turn: the saved chat tells how it goes on.
    await act(() => calls[1]!.handlers.onConversationMeta!(metaOf()));
    await lose(calls[1]!);
    hosted.savedDetail = saved([{ role: "user", content: "now", id: 7 }, { role: "assistant", content: "ready", id: 8 }]);
    await act(() => agent().retry());
    assert.equal(calls.length, 2);
    assert.deepEqual(texts(), ["user: now", "assistant: ready"]);
    assert.equal(agent().error, null);
    // A regenerate of an answer is a new message for the server.
    await act(() => agent().retry());
    assert.notEqual(calls[2]!.req.client_turn_id, calls[0]!.req.client_turn_id);
    assert.deepEqual(hosted.turnStops, []);
    // An edit takes the place of a lost turn, which can still run.
    await act(() => calls[2]!.handlers.onConversationMeta!(metaOf("9")));
    await lose(calls[2]!);
    await act(() => void agent().editAndResend(0, written("changed")));
    assert.deepEqual(hosted.turnStops, [[calls[2]!.req.client_turn_id, "local", true]]);
  } finally {
    await end();
  }
});

test("a turn that another tab stopped does not stay running here", async () => {
  const { agent, calls, act, texts, done: end } = await mountHosted();
  try {
    await act(() => agent().send("now"));
    await act(() => {
      calls[0]!.handlers.onConversationMeta!(metaOf());
      calls[0]!.handlers.onMessagePatch!("half");
    });
    assert.equal(agent().status, "streaming");
    hosted.savedDetail = saved([{ role: "user", content: "now", id: 7 }, { role: "assistant", content: "half", id: 8 }]);
    await act(async () => assert.equal(await calls[0]!.handlers.onGone!({ hadEvents: true }), null));
    assert.equal(agent().status, "idle");
    assert.equal(agent().error, null);
    assert.deepEqual(texts(), ["user: now", "assistant: half"]);
    assert.equal(calls.length, 1);
  } finally {
    await end();
  }
});

test("a retry that cannot read the lost turn's chat says why", async () => {
  const { agent, calls, act, done: end } = await mountHosted();
  const g = globalThis as { toastErrors?: string[] };
  try {
    await act(() => agent().send("now"));
    await act(() => calls[0]!.handlers.onConversationMeta!(metaOf()));
    await act(() => calls[0]!.handlers.onError!("lost", "connection_lost"));
    g.toastErrors = [];
    // The network is still down: the error and its Retry stay.
    await act(() => agent().retry());
    assert.deepEqual(g.toastErrors, ["auto.features.agent.panel.lib.stream.literal.1"]);
    assert.equal(agent().errorCode, "connection_lost");
    // Another tab deleted the chat.
    hosted.savedMissing = true;
    await act(() => agent().retry());
    assert.equal(g.toastErrors.length, 1);
    assert.equal(agent().errorCode, "agent.conversation.deleted");
    assert.equal(calls.length, 1);
  } finally {
    delete g.toastErrors;
    await end();
  }
});

test("a deleted chat says so when its turn cannot go on", async () => {
  const { agent, calls, act, done: end } = await mountHosted();
  try {
    await act(() => agent().send("now"));
    await act(() => calls[0]!.handlers.onConversationMeta!(metaOf()));
    hosted.savedMissing = true;
    assert.equal(await calls[0]!.handlers.onGone!({ hadEvents: true }), "agent.conversation.deleted");
    hosted.savedMissing = false;
    assert.equal(await calls[0]!.handlers.onGone!({ hadEvents: true }), "connection_lost");
  } finally {
    await end();
  }
});

const KEY_PICK = "openai::openai/gpt-4o";

/** Mount the hook as the web app, where a chat brings its own key's model. */
async function mountWebApp() {
  Object.assign(globalThis, { hostedWeb: true });
  const chat = await mount();
  return {
    ...chat,
    unmount: async () => {
      await chat.unmount();
      delete (globalThis as { hostedWeb?: boolean }).hostedWeb;
    },
  };
}

test("a chat's key pick leaves the composer with the chat", async () => {
  const { agent, act, unmount } = await mountWebApp();
  try {
    await act(() => {
      agent().setModel("openrouter/acme/credit");
      agent().setReasoningEffort("high");
    });
    await act(() => agent().openConversation("a", [], { keyPick: KEY_PICK }));
    assert.equal(agent().model, KEY_PICK);
    assert.equal(agent().reasoningEffort, null);
    await act(() => agent().openConversation("b", []));
    assert.equal(agent().model, "openrouter/acme/credit");
    assert.equal(agent().reasoningEffort, "high");
    await act(() => agent().openConversation("a", [], { keyPick: KEY_PICK }));
    await act(() => agent().newSession());
    assert.equal(agent().model, "openrouter/acme/credit");
  } finally {
    await unmount();
  }
});

test("a pick made by hand in a chat with a key pick goes on to the next chat", async () => {
  const { agent, act, unmount } = await mountWebApp();
  try {
    await act(() => agent().openConversation("a", [], { keyPick: KEY_PICK }));
    await act(() => agent().setModel("openrouter/acme/other"));
    await act(() => agent().newSession());
    assert.equal(agent().model, "openrouter/acme/other");
  } finally {
    await unmount();
  }
});

test("a chat that sent a turn on a key gets the key pick back when it opens again", async () => {
  const { agent, calls, act, unmount } = await mountWebApp();
  try {
    await act(() => agent().openConversation("a", []));
    await act(() => agent().setModel(KEY_PICK));
    await act(() => void agent().send("one"));
    assert.equal(calls.length, 1);
    await act(() => agent().openConversation("b", []));
    await act(() => agent().setModel("openrouter/acme/credit"));
    await act(() => void agent().activateConversation("a"));
    assert.equal(agent().model, KEY_PICK);
  } finally {
    await unmount();
  }
});

const CREDIT_PICK = "openrouter/acme/credit";
const askedModel = () => (globalThis as any).modelAsks.at(-1)[0];

/** Chat "a" streams with a follow-up in its queue, the user opens chat "b", and "a" then ends its turn. */
async function followUpBehind(chatA: { keyPick?: string }, chatB: { keyPick?: string }) {
  const { agent, calls, act, unmount } = await mountWebApp();
  try {
    await act(() => agent().setModel(CREDIT_PICK));
    await act(() => agent().openConversation("a", [], chatA));
    await act(() => void agent().send("one"));
    await act(() => void agent().midTurn.queue("follow-up"));
    await act(() => agent().openConversation("b", [], chatB));
    const composer = agent().model;
    await act(() =>
      calls[0]!.handlers.onDone!({ assistant_message: "hi", model: null, served_model: null, stats: null } as any),
    );
    await act(() => calls[0]!.close());
    await act(() => new Promise((resolve) => setTimeout(resolve, 20)) as any);
    assert.equal(calls.length, 2);
    assert.equal(calls[1]!.req.conversation_id, "a");
    return { composer, followUp: askedModel() };
  } finally {
    await unmount();
  }
}

test("a queued follow-up of a chat on a key stays on the key when a chat on credit is open", async () => {
  assert.deepEqual(await followUpBehind({ keyPick: KEY_PICK }, {}), { composer: CREDIT_PICK, followUp: KEY_PICK });
});

test("a queued follow-up of a chat on credit stays on credit when a chat on a key is open", async () => {
  assert.deepEqual(await followUpBehind({}, { keyPick: KEY_PICK }), { composer: KEY_PICK, followUp: CREDIT_PICK });
});

/** Chat "b" waits for a free stream after a send on `sentOn`; the user then picks `later` in `pickedIn`. */
async function waitsForAStream(sentOn: string, later: string, pickedIn: "b" | "d") {
  const { agent, calls, act, unmount } = await mountWebApp();
  try {
    await act(() => agent().setModel(sentOn));
    for (const id of ["s1", "s2", "s3", "s4"]) {
      await act(() => agent().openConversation(id, []));
      await act(() => void agent().send("x"));
    }
    await act(() => agent().openConversation("b", []));
    await act(() => void agent().send("waits"));
    assert.equal(agent().status, "queued");
    if (pickedIn === "d") await act(() => agent().openConversation("d", []));
    await act(() => agent().setModel(later));
    if (pickedIn === "d") await act(() => void agent().activateConversation("b"));
    await act(() =>
      calls[0]!.handlers.onDone!({ assistant_message: "hi", model: null, served_model: null, stats: null } as any),
    );
    await act(() => calls[0]!.close());
    await act(() => new Promise((resolve) => setTimeout(resolve, 20)) as any);
    assert.equal(calls.length, 5);
    assert.equal(calls[4]!.req.conversation_id, "b");
    const ranOn = askedModel();
    await act(() => agent().openConversation("e", []));
    await act(() => void agent().activateConversation("b"));
    return { ranOn, composer: agent().model };
  } finally {
    await unmount();
  }
}

test("a message that waits for a free stream runs on the pick it was sent with", async () => {
  assert.equal((await waitsForAStream(KEY_PICK, CREDIT_PICK, "d")).ranOn, KEY_PICK);
  assert.equal((await waitsForAStream(CREDIT_PICK, KEY_PICK, "d")).ranOn, CREDIT_PICK);
});

test("a pick made while a message waits is for the next message and stays in the chat", async () => {
  assert.deepEqual(await waitsForAStream(KEY_PICK, CREDIT_PICK, "b"), { ranOn: KEY_PICK, composer: CREDIT_PICK });
  assert.deepEqual(await waitsForAStream(CREDIT_PICK, KEY_PICK, "b"), { ranOn: CREDIT_PICK, composer: KEY_PICK });
});

test("a key picked by hand stays in the composer for a new chat", async () => {
  const { agent, act, unmount } = await mountWebApp();
  try {
    await act(() => agent().openConversation("a", []));
    await act(() => agent().setModel(KEY_PICK));
    await act(() => void agent().send("one"));
    await act(() => agent().newSession());
    assert.equal(agent().model, KEY_PICK);
  } finally {
    await unmount();
  }
});

test("a chat on a key that the user moves to credit does not take the key back", async () => {
  const { agent, act, unmount } = await mountWebApp();
  try {
    await act(() => agent().openConversation("a", [], { keyPick: KEY_PICK }));
    await act(() => void agent().send("one"));
    await act(() => agent().setModel(CREDIT_PICK));
    await act(() => agent().openConversation("b", []));
    await act(() => void agent().activateConversation("a"));
    assert.equal(agent().model, CREDIT_PICK);
  } finally {
    await unmount();
  }
});

test("the Mac app keeps one pick for all chats", async () => {
  const { agent, act, unmount } = await mount();
  try {
    await act(() => agent().openConversation("a", [], { keyPick: KEY_PICK }));
    assert.equal(agent().model, null);
  } finally {
    await unmount();
  }
});

test("a chat that starts in the background keeps its folder and its worktree choice, and leaves an empty chat", async () => {
  const folder = { provider: "local" as const, repository: null, path: "/p/app" };
  for (const workspace of [null, folder, { ...folder, envMode: "worktree" as const }]) {
    const { agent, calls, act, unmount } = await mount({}, null, workspace);
    try {
      await act(() => {
        agent().send("go");
        agent().newSession();
      });
      assert.equal(calls.length, 1);
      const sent = calls[0]!.req.workspace as { repo_path?: string; env_mode?: string } | null | undefined;
      assert.equal(sent?.repo_path, workspace?.path);
      assert.equal(sent?.env_mode === "worktree", Boolean(workspace && "envMode" in workspace));
      assert.equal(calls[0]!.handlers.signal!.aborted, false);
      assert.deepEqual(agent().messages, []);
      assert.equal(agent().conversationId, null);
      assert.deepEqual(agent().lostStarts, []);
    } finally {
      await unmount();
    }
  }
});

test("a background start that fails before it has an id can come back on screen", async () => {
  const { agent, calls, act, unmount } = await mount();
  try {
    const started = agent().sessionKey;
    await act(() => {
      agent().send("go");
      agent().newSession();
    });
    await act(() => calls[0]!.handlers.onError!("no server"));
    assert.deepEqual(agent().lostStarts, [started]);
    await act(() => assert.equal(agent().showSession(started), true));
    assert.equal(agent().messages[0]!.content, "go");
    assert.equal(agent().status, "error");
    assert.deepEqual(agent().lostStarts, []);
    assert.equal(agent().showSession("gone"), false);
  } finally {
    await unmount();
  }
});

type ToolStream = Record<string, (arg: unknown, at?: number) => void>;
const engine = globalThis as {
  engineChats?: boolean;
  toolCards?: Set<string>;
  toolStreams?: Map<string, ToolStream>;
  approvalCalls?: unknown[][];
  approvalOk?: boolean;
  inputOutcome?: string;
};

/** Mount the hook with chats of the local engine. `stream` opens or closes a card as the tools' own stream does. */
async function mountEngine() {
  Object.assign(engine, { engineChats: true, toolCards: new Set(), toolStreams: new Map(), approvalCalls: [] });
  const mounted = await mount();
  const card = (id: string) => ({ id, tool: "submit_job", arguments: {} });
  return {
    ...mounted,
    card,
    ids: () => mounted.agent().pendingApprovals.map(({ id }) => id),
    streams: () => [...engine.toolStreams!.keys()],
    open: (chat: string) => mounted.act(() => mounted.agent().openConversation(chat, RUNNING.slice(0, 2))),
    ask: (chat: string, id: string) =>
      mounted.act(() => {
        engine.toolCards!.add(id);
        engine.toolStreams!.get(chat)!.onPendingApproval!(card(id));
      }),
    finish: async () => {
      await mounted.unmount();
      for (const key of ["engineChats", "toolCards", "toolStreams", "approvalCalls", "approvalOk", "inputOutcome"] as const)
        delete engine[key];
    },
  };
}

test("the card of a Skynet tool shows once, stays when a turn starts or ends, and gets one answer", async () => {
  const { agent, calls, act, card, ids, open, ask, finish } = await mountEngine();
  try {
    await open("c1");
    await ask("c1", "s1");
    // The stream gives an open card again after a reconnect.
    await ask("c1", "s1");
    assert.deepEqual(ids(), ["s1"]);
    await act(() => agent().send("go"));
    assert.deepEqual(ids(), ["s1"]);
    // The CLI's own card belongs to its turn.
    await act(() => calls[0]!.handlers.onPendingApproval!(card("t1")));
    assert.deepEqual(ids().sort(), ["s1", "t1"]);
    await act(() => calls[0]!.handlers.onDone!(done));
    assert.deepEqual(ids(), ["s1"]);
    await act(() => agent().confirmApproval("s1", true));
    assert.deepEqual(ids(), []);
    assert.deepEqual(engine.approvalCalls!.map(([id, approved]) => [id, approved]), [["s1", true]]);
  } finally {
    await finish();
  }
});

test("a Skynet card comes back after a lost answer, and goes when a new stream does not have it", async () => {
  const { agent, act, ids, open, ask, finish } = await mountEngine();
  try {
    await open("c1");
    await ask("c1", "s1");
    engine.approvalOk = false;
    await act(() => agent().confirmApproval("s1", true));
    assert.deepEqual(ids(), ["s1"]);
    await ask("c1", "s2");
    await act(() => engine.toolStreams!.get("c1")!.onOpenCards!(new Set(["s2"])));
    assert.deepEqual(ids(), ["s2"]);
  } finally {
    await finish();
  }
});

test("the panel gets the result of a Skynet tool from the tool's own stream, and the turn's copy only ends the row", async () => {
  const { agent, calls, act, open, toolEnds, finish } = await mountEngine();
  try {
    await open("c1");
    await act(() => agent().send("go"));
    const { onToolStart, onToolEnd } = calls[0]!.handlers;
    const tool = "start_optimization";
    const result = { tab: { kind: "setup" } };
    await act(() => onToolStart!({ id: "row", tool, arguments: {}, reason: "" }));
    const end = (at: number) => act(() => engine.toolStreams!.get("c1")!.onToolEnd!({ id: "call", tool, status: "ok", result }, at));
    await end(Date.now());
    await act(() => onToolEnd!({ id: "row", tool, status: "ok", result }));
    assert.deepEqual(toolEnds, [["row", tool, result, true]]);
    // This call ended while the user was in another chat.
    await end(1);
    assert.deepEqual(toolEnds.slice(1), [["call", tool, result, false]]);
  } finally {
    await finish();
  }
});

test("two calls of one Skynet tool that run together each end their own row", async () => {
  const { agent, calls, act, open, toolEnds, finish } = await mountEngine();
  try {
    await open("c1");
    await act(() => agent().send("go"));
    const tool = "start_optimization";
    for (const id of ["row1", "row2"]) {
      await act(() => calls[0]!.handlers.onToolStart!({ id, tool, arguments: {}, reason: "" }));
    }
    for (const id of ["call1", "call2"]) {
      await act(() => engine.toolStreams!.get("c1")!.onToolEnd!({ id, tool, status: "ok", result: id }, Date.now()));
    }
    assert.deepEqual(toolEnds.map(([id, , result]) => [id, result]), [["row1", "call1"], ["row2", "call2"]]);
  } finally {
    await finish();
  }
});

test("two calls of one Skynet tool that end in the other order keep their own results", async () => {
  const { agent, calls, act, open, toolEnds, finish } = await mountEngine();
  try {
    await open("c1");
    await act(() => agent().send("go"));
    const tool = "start_optimization";
    const start = (id: string, nativeId?: string) =>
      act(() => calls[0]!.handlers.onToolStart!({ id, tool, arguments: {}, reason: "", ...(nativeId ? { nativeId } : {}) }));
    const end = (id: string, nativeId?: string) =>
      act(() => engine.toolStreams!.get("c1")!.onToolEnd!({ id, tool, status: "ok", result: id, ...(nativeId ? { nativeId } : {}) }, Date.now()));
    await start("row1", "use1");
    await start("row2", "use2");
    await start("row3");
    await end("call2", "use2");
    // The row of this call is not here. It takes the one row with no id, and never the row of another id.
    await end("call4", "use4");
    await end("call1", "use1");
    await end("call5", "use5");
    assert.deepEqual(toolEnds.map(([id, , result]) => [id, result]), [["row2", "call2"], ["row3", "call4"], ["row1", "call1"], ["call5", "call5"]]);
  } finally {
    await finish();
  }
});

for (const cut of ["stop", "error"] as const) {
  test(`a tool that ran when the user steered ends with a turn that ends by ${cut}, and takes no later result`, async () => {
    const { agent, calls, act, open, toolEnds, finish } = await mountEngine();
    try {
      await open("c1");
      await act(() => agent().send("go"));
      const tool = "start_optimization";
      const first = calls[0]!.handlers;
      await act(() => first.onToolStart!({ id: "old", tool, arguments: {}, reason: "" }));
      await act(() => first.onSteerApplied!({ ids: ["s1"], text: "also" }));
      await act(() => (cut === "stop" ? agent().stop() : first.onError!("cut")));
      const rows = () => agent().messages.flatMap((message) => message.toolCalls ?? []);
      assert.deepEqual(rows().map((row) => [row.id, row.status]), [["old", "error"]]);
      await act(() => agent().send("again"));
      await act(() => calls[1]!.handlers.onToolStart!({ id: "new", tool, arguments: {}, reason: "" }));
      await act(() => engine.toolStreams!.get("c1")!.onToolEnd!({ id: "call", tool, status: "ok", result: 1 }, Date.now()));
      assert.deepEqual(toolEnds.map(([id]) => id), ["new"]);
    } finally {
      await finish();
    }
  });
}

test("only the open chat follows its Skynet cards, and another chat does not show them", async () => {
  const { ids, streams, open, ask, finish } = await mountEngine();
  try {
    await open("c1");
    await ask("c1", "s1");
    await open("c2");
    assert.deepEqual(streams(), ["c2"]);
    assert.deepEqual(ids(), []);
    await ask("c2", "s2");
    assert.deepEqual(ids(), ["s2"]);
    await open("c1");
    assert.deepEqual(streams(), ["c1"]);
    assert.ok(!ids().includes("s2"));
  } finally {
    await finish();
  }
});

test("a chat on the engine joins its running turn after a reload, and its stop goes to the engine", async () => {
  const { agent, calls, act, finish } = await mountEngine();
  hosted.turnStops = [];
  try {
    noteRunningTurn("c1", "7");
    await act(() => agent().openConversation("c1", RUNNING, { savedAt: "2026-01-01T00:00:00Z" }));
    assert.deepEqual(calls.map(({ req }) => req), [{ turnId: "7", conversationId: "c1", steerKey: "turn:7" }]);
    const { handlers } = calls[0]!;
    await act(() => {
      handlers.onFollow!();
      handlers.onConversationMeta!(metaOf());
      handlers.onMessagePatch!("Look");
    });
    assert.equal(agent().status, "streaming");
    assert.equal(agent().messages.at(-1)!.content, "Look");
    await act(() => agent().stop());
    assert.equal(hosted.turnStops.length, 1);
    assert.equal(hosted.turnStops[0]![0], "turn:7");
  } finally {
    noteRunningTurn("c1", null);
    delete hosted.turnStops;
    await finish();
  }
});
