// The web side of `contracts/chat-stream/` (see `contracts/README.md`). Each recorded stream goes as
// bytes through the real SSE reader, the event dispatcher and the chat hook. The chat that the hook
// then shows must be the transcript that the fixture expects. The server tests read the same files.
import assert from "node:assert/strict";
import { existsSync, readFileSync, readdirSync } from "node:fs";
import { registerHooks } from "node:module";
import { test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

import type { AgentMessage, AgentToolCall } from "@/shared/ui/agent/types";
import type { useGeneralistAgent as Hook } from "../hooks/use-generalist-agent";

const stubs: Record<string, string> = {
  "../lib/engine-turns":
    "export const engineSteerChannel = (_key, other) => other;" +
    "export const onEngine = () => false; export const isEngineTurn = () => false;",
  "./engine-turns":
    "export const engineSteerChannel = (_key, other) => other;" +
    "export const onEngine = () => false; export const isEngineTurn = () => false;" +
    ["answerEngineApproval", "answerEngineQuestion", "engineChatOf", "joinEngineTurn", "runEngineTurn", "stopEngineSubagent", "stopEngineTurn"]
      .map((name) => `export const ${name} = () => null;`)
      .join(""),
  "./use-worktree-setup": "export const settledWorkspace = async (workspace) => workspace;",
  "react-toastify": "export const toast = { info() {}, error() {} };",
  "@/features/local-runtime":
    "export const localAgentEffort = () => null; export const localAgentModel = async () => null;" +
    "export class ModelNotSentError extends Error {}" +
    "export const localModelRefusalMessage = () => null; export const noteTurnRefusal = () => {};" +
    "export const pickedCliAccount = () => undefined; export const useLocalStatus = () => ({});" +
    "export const hostCliCapabilities = () => null; export const isHostCliModelId = () => false;" +
    "export const hostCliChatModes = () => ['supervised']; export const hostCliTurnModel = () => null;",
  "@/features/settings":
    "export const composerSeed = () => ({ model: null, effort: null });" +
    "export const readPref = () => false; export const rememberComposerPick = () => {};",
  "@/shared/lib/messages": "export const msg = (k) => k; export const formatMsg = (k) => k;",
  "@/shared/lib/i18n": "export const I18N_KEY = {}; export const tI18n = (k) => k;",
  "@/shared/lib/user-error": "export const knownErrorCodeMessage = () => undefined;",
  "@/shared/lib/model-catalog": "export const isSavedKeyPick = () => false;",
  "@/shared/lib/runtime-locale": "export const getActiveLocale = () => 'en';",
  "@/shared/lib/paired-may": "export const pairedMay = () => true;",
  "@/shared/lib/runtime-env":
    "export const isLocalMode = () => !globalThis.contractDetached; export const getRuntimeEnv = () => ({ apiUrl: '' });",
  "@/shared/lib/api":
    "export const webPicked = () => false; export const hostedRunsAvailable = () => false;" +
    "export const apiUrl = (p) => p; export const getApiAuthAccount = () => 'user';" +
    "export const announceWalletChange = () => {};" +
    "export const postAgentSteer = async () => null; export const withdrawAgentSteers = async () => null;" +
    "export const fetchWithAuthRetry = async (url) => {" +
    " if (url.endsWith('/stop')) return new Response(null, { status: 204 });" +
    " globalThis.contractRequests.push(url);" +
    " const stream = globalThis.contractStreams.shift();" +
    " return stream ? new Response(stream) : new Response(null, { status: 410 }); };",
  "../lib/conversation-api": "export const loadConversation = async () => ({ detail: null });",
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
    for (const ext of base ? [".ts", "/index.ts"] : []) {
      const url = new URL(base!.href + ext);
      if (existsSync(url)) return { shortCircuit: true, url: url.href };
    }
    return nextResolve(specifier, context);
  },
});

// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
const { useGeneralistAgent } = (await import("../hooks/use-generalist-agent.ts")) as {
  useGeneralistAgent: typeof Hook;
};
const { createRoot } = await import("react-dom/client");
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
const { noteRunningTurn } = await import("./stream-events.ts");

type Json = Record<string, unknown>;
type Agent = ReturnType<typeof Hook>;
interface Expected {
  user_message: string;
  /** The user did not send the message here, but opened the chat while this turn ran. */
  joined_turn?: string;
  /** The user stops the turn after this many events. */
  stop_after?: number;
  /** What the chat shows while the stream is still open after this many events. */
  checkpoints?: { after_events: number; transcript: Json }[];
  transcript: Json;
}

/** Leave out what the transcript does not write: null, undefined, false, "", [] and {}. */
function compact(fields: Json): Json {
  return Object.fromEntries(
    Object.entries(fields).filter(
      ([, v]) => v != null && v !== false && v !== "" && !(typeof v === "object" && Object.keys(v).length === 0),
    ),
  );
}

function toolView(call: AgentToolCall): Json {
  const p = (call.payload ?? {}) as Json;
  const pending = call.id.startsWith("pending:");
  return compact({
    // A call that did not start has no id from the server.
    id: pending ? null : call.id,
    tool: call.tool,
    status: pending ? "pending" : p.stopped ? "stopped" : call.status,
    reason: call.reason,
    kind: p.kind,
    parent_id: p.parentId,
    arguments: p.arguments,
    output: p.liveOutput,
    result: p.result,
    changes: (p.changes as { path: string; change: string; diff: string; oldPath?: string }[] | undefined)?.map((c) =>
      compact({ path: c.path, change: c.change, diff: c.diff, old_path: c.oldPath }),
    ),
    exit_code: p.exitCode,
    media: p.media,
    start_failure: p.startFailure,
    waiting: p.waiting,
    can_stop: p.stoppable,
    background: p.background,
    background_end: p.backgroundEnd
      ? compact({
          end: p.backgroundEnd,
          reason: p.backgroundReason,
          exit_code: p.backgroundExitCode,
          output: p.backgroundOutput,
        })
      : null,
    transcript: (p.transcript as { kind: string; text: string; tools: number }[] | undefined)?.map((t) =>
      compact({ kind: t.kind, text: t.text, after_tools: t.tools }),
    ),
    auto_review_denied: call.autoReviewDenied,
    declined: call.userDeclined,
  });
}

function messageView(m: AgentMessage): Json {
  return compact({
    role: m.role,
    id: m.id,
    text: m.content,
    steer: m.steer,
    compaction: m.compaction
      ? compact({
          summary: m.compaction.summary,
          reason: m.compaction.reason,
          summarized_turns: m.compaction.summarizedTurns,
          tokens_before: m.compaction.tokensBefore,
          tokens_after: m.compaction.tokensAfter,
          cents: m.compaction.cents,
        })
      : null,
    side_cents: m.sideCents,
    thinking: m.thinkingSegments
      ?.filter((s) => s.reasoning)
      .map((s) => compact({ text: s.reasoning, after_tools: s.toolsBefore, summary: s.summary })),
    narration: m.narration?.map((n) => compact({ text: n.text, after_tools: n.toolsBefore })),
    plan: m.plan,
    start_steps: m.startSteps?.map((s) =>
      compact({ id: s.id, state: s.state, saved_copy: s.savedCopy, new: s.fresh, problem: s.problem }),
    ),
    tools: m.toolCalls?.map(toolView),
    todos: m.todos
      ? compact({
          explanation: m.todos.explanation,
          steps: m.todos.steps.map((s) => compact({ step: s.step, status: s.status, active_form: s.activeForm })),
          cut_short: m.todos.cutShort,
        })
      : null,
    notices: m.notices?.map((n) =>
      compact({
        kind: n.kind,
        level: n.level,
        // The web words this notice itself, in the user's language.
        text: n.kind === "compaction" ? null : n.message,
        retry_in_s: n.retryInS,
        mcp_sign_in: n.mcpSignIn
          ? {
              chat_id: n.mcpSignIn.chatId,
              provider_thread_id: n.mcpSignIn.providerThreadId,
              server: n.mcpSignIn.server,
              requested: n.mcpSignIn.requested,
            }
          : null,
      }),
    ),
    requests: m.requests?.map((request) => compact({ ...request })),
    model: m.model,
    served_model: m.servedModel,
    stats: m.stats
      ? compact({
          input_tokens: m.stats.inputTokens,
          output_tokens: m.stats.outputTokens,
          cents: m.stats.cents,
          duration_ms: m.stats.durationMs,
        })
      : null,
  });
}

const STATE: Record<string, string> = { streaming: "streaming", done: "done", error: "error", idle: "stopped" };

/** The hook's state in the words of `contracts/README.md`. */
function transcriptOf(agent: Agent, titles: Map<string, string>): Json {
  const lost = agent.errorCode === "connection_lost";
  const id = agent.conversationId;
  return compact({
    state: lost ? "lost" : STATE[agent.status],
    error_code: lost ? null : agent.errorCode,
    // The web has its own words for a known code.
    error_message: agent.errorCode ? null : agent.error,
    conversation: id ? { id, title: titles.get(id) } : null,
    messages: agent.messages.map(messageView),
    approvals: agent.pendingApprovals.map((a) =>
      compact({
        id: a.id,
        tool: a.tool,
        arguments: a.arguments,
        exact_numbers: a.exact_numbers,
        chat_rule: a.chat_rule,
        comment: a.comment,
        auto_review_denied: a.auto_review?.denied,
        kind: a.kind,
        title: a.title,
        detail: a.detail,
        reason: a.reason,
        once_only: a.session_scope === false,
        options: a.options,
        parent_id: a.parentId,
      }),
    ),
    questions: [...agent.pendingInputs, ...agent.lateInputs].map((request) =>
      compact({
        request_id: request.requestId,
        expired: agent.lateInputs.includes(request),
        questions: request.questions.map((q) =>
          compact({
            id: q.id,
            question: q.question,
            header: q.header,
            options: q.options.map((o) => compact({ label: o.label, description: o.description })),
            multi_select: q.multiSelect,
            max_selections: q.maxSelections,
            optional: q.optional,
          }),
        ),
      }),
    ),
    compacting: agent.compacting
      ? compact({ reason: agent.compacting.reason, summarized_turns: agent.compacting.summarizedTurns })
      : null,
    context: agent.contextUsage
      ? compact({
          used_tokens: agent.contextUsage.usedTokens,
          context_window: agent.contextUsage.contextWindow,
          cost_usd: agent.contextUsage.costUsd,
        })
      : null,
    goal: agent.goal ? compact({ ...agent.goal }) : null,
    suggestions: agent.promptSuggestions,
  });
}

/** One frame of a recorded stream. A comment and a repeat of a rejoin are no events for the checkpoints. */
interface Frame {
  text: string;
  isEvent: boolean;
}

/** Cut a recorded stream into its connections: a new one starts where the numbers go back. */
function connectionsOf(stream: string): Frame[][] {
  const connections: Frame[][] = [[]];
  let newest = 0;
  let previous = 0;
  for (const text of stream.split(/(?<=\n\n)/)) {
    const number = Number(/^id: (?:.*:)?(\d+)$/m.exec(text)?.[1] ?? NaN);
    if (number <= previous) connections.push([]);
    if (!Number.isNaN(number)) previous = number;
    const isRepeat = number <= newest;
    connections.at(-1)!.push({ text, isEvent: /^data:/m.test(text) && !isRepeat });
    if (number > newest) newest = number;
  }
  return connections;
}

/**
 * Give the stream to the hook, and return the transcript at each checkpoint and at the end. A stream with the ids
 * of a turn's log goes to the web app, which joins such a turn again. The Mac app's server sends no ids.
 */
async function play(stream: string, expected: Expected): Promise<{ checkpoints: Json[]; transcript: Json }> {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://web.test" });
  Object.assign(globalThis, { window: dom.window, document: dom.window.document, IS_REACT_ACT_ENVIRONMENT: true });
  const detached = /^id: [0-9a-f]{16}:/m.test(stream);
  const connections = connectionsOf(stream);
  const bodies: ReadableStreamDefaultController<Uint8Array>[] = [];
  const requests: string[] = [];
  Object.assign(globalThis, {
    contractDetached: detached,
    contractRequests: requests,
    contractStreams: connections.map(
      () => new ReadableStream<Uint8Array>({ start: (controller) => void bodies.push(controller) }),
    ),
  });
  const titles = new Map<string, string>();
  const agent: { current: Agent | null } = { current: null };
  function Probe() {
    agent.current = useGeneralistAgent({
      wizardState: {} as never,
      trustMode: "supervised",
      onConversationMeta: (id, title) => void titles.set(id, title),
      onConversationTitle: (id, title, cut) => {
        if (titles.get(id) === cut) titles.set(id, title);
      },
    });
    return null;
  }
  const act = (fn: () => void) =>
    React.act(async () => {
      fn();
      await new Promise((resolve) => setTimeout(resolve, 5));
    });
  const root = createRoot(document.getElementById("root")!);
  await act(() => root.render(React.createElement(Probe)));
  if (expected.joined_turn) {
    const { id, title } = expected.transcript.conversation as { id: string; title: string };
    // The chat list has the title, and the saved chat names the turn.
    titles.set(id, title);
    noteRunningTurn(id, expected.joined_turn);
    const message = { role: "user", content: expected.user_message, id: Number(expected.joined_turn) } as const;
    await act(() => agent.current!.openConversation(id, [message]));
  } else await act(() => void agent.current!.send(expected.user_message as never));

  const seen: Json[] = [];
  const stops = [...(expected.checkpoints ?? []).map((c) => c.after_events), expected.stop_after ?? 0];
  let events = 0;
  for (const [index, frames] of connections.entries()) {
    const body = bodies[index]!;
    let waiting = "";
    const flush = () =>
      act(() => {
        // Seven bytes at a time cuts characters and line ends in two.
        const bytes = new TextEncoder().encode(waiting);
        for (let at = 0; at < bytes.length; at += 7) body.enqueue(bytes.slice(at, at + 7));
        waiting = "";
      });
    for (const { text, isEvent } of frames) {
      waiting += text;
      if (!isEvent) continue;
      events += 1;
      if (!stops.includes(events)) continue;
      await flush();
      if (events === expected.stop_after) await act(() => agent.current!.stop());
      else seen.push(transcriptOf(agent.current!, titles));
    }
    await flush();
    await act(() => body.close());
    // A network that comes back ends the wait before the next try.
    if (detached) await act(() => void window.dispatchEvent(new window.Event("online")));
  }
  if (detached) {
    const turn = "/optimizations/generalist-agent/turns/";
    assert.equal(requests[0]!.startsWith(turn), Boolean(expected.joined_turn));
    assert.ok(requests.slice(1).every((url) => url.startsWith(turn) && /\?last_event_id=[0-9a-f]{16}:\d+$/.test(url)));
    assert.equal(requests.length >= connections.length, true);
  }
  const transcript = transcriptOf(agent.current!, titles);
  await act(() => root.unmount());
  // JSON has no undefined, and the hook's objects have other prototypes.
  return JSON.parse(JSON.stringify({ checkpoints: seen, transcript }));
}

const fixtures = new URL("../../../../../contracts/chat-stream/fixtures/", import.meta.url);
const names = readdirSync(fixtures).filter((f) => f.endsWith(".sse")).map((f) => f.slice(0, -4));

test("the contract has recorded streams", () => {
  assert.ok(names.length > 0);
});

for (const name of names) {
  test(`the web app shows the expected transcript of the recorded stream "${name}"`, async () => {
    const stream = readFileSync(new URL(`${name}.sse`, fixtures), "utf8");
    const expected = JSON.parse(readFileSync(new URL(`${name}.expected.json`, fixtures), "utf8")) as Expected;
    const shown = await play(stream, expected);
    (expected.checkpoints ?? []).forEach((checkpoint, i) =>
      assert.deepEqual(shown.checkpoints[i], checkpoint.transcript, `after ${checkpoint.after_events} events`),
    );
    assert.deepEqual(shown.transcript, expected.transcript);
  });
}
