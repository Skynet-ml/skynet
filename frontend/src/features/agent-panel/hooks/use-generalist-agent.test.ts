import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { test } from "node:test";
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
  "react-toastify": "export const toast = { info() {}, error(m) { (globalThis.toastErrors ??= []).push(m); } };",
  "@/features/local-runtime":
    "export const localAgentEffort = () => null;" +
    "export const localAgentModel = async () => globalThis.cliModel ?? null;" +
    "export const localModelRefusalMessage = () => null;" +
    "export const useLocalStatus = () => ({});" +
    "export const hostCliCapabilities = () => globalThis.cliCaps ?? null;" +
    "export const hostCliTurnModel = (pick) => pick ?? globalThis.cliTurnModel ?? null;",
  "@/features/settings":
    "export const composerSeed = () => ({ model: null, effort: null });" +
    "export const rememberComposerPick = () => {};",
  "@/shared/lib/messages": "export const msg = (k) => k; export const formatMsg = (k) => k;",
  "@/shared/lib/i18n": "export const I18N_KEY = { BILLING_INSUFFICIENT_FUNDS: 'funds' };",
  "@/shared/lib/user-error":
    "export const knownErrorCodeMessage = (c, p) => (c === 'agent.cli.updating' ? `${c}:${p?.cli}` : undefined);",
  "@/shared/lib/runtime-locale": "export const getActiveLocale = () => 'en';",
  "@/shared/lib/runtime-env": "export const isLocalMode = () => true;",
  "@/shared/lib/api":
    "export const webPicked = () => false;" +
    "export const postAgentSteer = async () => null;" +
    "export const withdrawAgentSteers = async () => null;",
  "../lib/stream":
    "export const streamGeneralistAgent = (req, handlers) => new Promise((resolve) =>" +
    " globalThis.agentTestCalls.push({ req, handlers, close: resolve }));" +
    "export const streamCompaction = async () => {};" +
    "export const confirmGeneralistApproval = async (...args) => {" +
    " (globalThis.approvalCalls ??= []).push(args); await globalThis.approvalGate;" +
    " return globalThis.approvalOk ?? true; };" +
    "export const submitUserInput = async () => {" +
    " await globalThis.inputGate; return globalThis.inputOk ?? true; };" +
    "export const stopCliSubagent = async (id) => {" +
    " (globalThis.subagentStops ??= []).push(id); await globalThis.subagentGate;" +
    " return globalThis.subagentStopOutcome ?? 'cancelled'; };" +
    "export const prewarmHostCli = async () => {};",
  "../lib/conversation-api": "export const loadConversation = async () => ({ detail: null });",
  "../lib/chat-media": "export const deleteChatMedia = async () => {};",
};
const src = new URL("../../../", import.meta.url);
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (stubs[specifier]) {
      return { shortCircuit: true, url: `data:text/javascript,${encodeURIComponent(stubs[specifier])}` };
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
});

const { LIVE_OUTPUT_MAX_CHARS, tailOutput, useGeneralistAgent } = await import(
  "./use-generalist-agent.ts"
);
const { BACKGROUND_WAKE } = await import("../lib/screen-agent.ts");
const { createRoot } = await import("react-dom/client");

interface Call {
  req: Record<string, unknown>;
  handlers: Record<string, (...args: unknown[]) => void> & { signal: AbortSignal };
  close: () => void;
}
type Agent = ReturnType<typeof useGeneralistAgent>;

/** Render the hook; ``titles`` records each ``onConversationTitle`` call. */
async function mount(environmentId: string | null = null) {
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
  const agent: { current: Agent | null } = { current: null };
  function Probe() {
    agent.current = useGeneralistAgent({
      wizardState: {} as never,
      trustMode: "supervised",
      environmentId,
      onConversationTitle: (...args) => titles.push(args),
      onConversationTitleMissed: (...args) => missed.push(args),
      onAfterWake: (id) => afterWake.push(id),
    });
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  await React.act(async () => root.render(React.createElement(Probe)));
  const act = (fn: () => void) => React.act(async () => fn());
  return { agent: () => agent.current!, calls, titles, missed, afterWake, act, unmount: () => React.act(async () => root.unmount()) };
}

const done = { assistant_message: "hi", model: null, served_model: null, stats: null };

test("a refusal shows the translation of its code, or the server's text", async () => {
  const { agent, calls, act, unmount } = await mount();
  try {
    for (const [args, shown] of [
      [["Codex is updating now.", "agent.cli.updating", { cli: "Codex" }], "agent.cli.updating:Codex"],
      // A refusal of the request itself has no params, so its template would show an empty placeholder.
      [["Codex is updating now.", "agent.cli.updating"], "Codex is updating now."],
      [["Something else.", "agent.cli.unknown", {}], "Something else."],
      [["No credit.", "funds", {}], "agent.error.insufficient_funds"],
    ] as const) {
      await act(() => agent().send("go"));
      await act(() => calls.at(-1)!.handlers.onError!(...args));
      assert.equal(agent().error, shown);
    }
  } finally {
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
  const { agent, calls, act, unmount } = await mount("env-1");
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

test("a failed answer brings no old card into the next queued turn", async () => {
  const { agent, calls, act, unmount } = await mount();
  const g = globalThis as {
    approvalCalls?: unknown[][];
    approvalOk?: boolean;
    approvalGate?: Promise<void>;
    inputOk?: boolean;
    inputGate?: Promise<void>;
  };
  g.approvalCalls = [];
  g.approvalOk = false;
  g.inputOk = false;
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
  } finally {
    delete g.approvalCalls;
    delete g.approvalOk;
    delete g.approvalGate;
    delete g.inputOk;
    delete g.inputGate;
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
        getConversation: async () => (reads++, { messages: saved }),
        hideKickoffs: (m: unknown) => m,
        noteMissedReply: (chat: string) => missed.push(chat),
      });
      const rows = React.useMemo(() => [{ id: "c1", updatedAt: at }], [at]);
      useReloadOnServerTurn(id, busy, idle, rows, reload);
      return null;
    }
    const root = createRoot(document.getElementById("root")!);
    const savedAt = (at: string) => React.act(async () => root.render(React.createElement(Probe, { at })));
    const session = () => ({
      key: agent.sessionKey,
      error: agent.error,
      goal: agent.goal?.objective,
      queued: agent.midTurn.queued.map((q) => q.text),
      paused: agent.midTurn.paused,
      usage: agent.contextUsage,
    });
    try {
      await savedAt("1");
      await React.act(async () => agent.send("one"));
      const h = calls[0]!.handlers;
      await React.act(async () => {
        h.onConversationMeta!({ conversation_id: "c1", title: "one" });
        h.onGoalUpdate!({ objective: "Ship it", status: "active" });
        h.onContextUsage!({ used_tokens: 10, max_tokens: 100 });
      });
      await React.act(async () => agent.midTurn.queue("later"));
      await React.act(async () => (end === "error" ? h.onError!("model failed") : agent.stop()));
      await savedAt("2");
      const before = session();
      assert.equal(Boolean(before.error), end === "error");
      assert.equal(before.goal, "Ship it");
      assert.deepEqual(before.queued, ["later"]);
      assert.ok(before.usage);

      // A pin moves the saved time and adds no message.
      saved = [{ role: "user", content: "one" }];
      await savedAt("3");
      assert.deepEqual(session(), before);

      saved = [...saved, { role: "assistant", content: "server reply" }];
      await savedAt("4");
      assert.deepEqual(session(), before);
      if (end === "stop") {
        assert.equal(reads, 2);
        assert.equal(agent.messages.at(-1)?.content, "server reply");
      } else {
        // The error and its Retry stay on view, so the panel notes the chat for a later read.
        assert.deepEqual(missed, ["c1", "c1"]);
      }
    } finally {
      await React.act(async () => root.unmount());
    }
  });
}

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
      assert.equal(await agent().reloadConversation("c1", async () => saved), true);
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
      await agent().reloadConversation("c1", async () => said("one", "hi", "woke", "it ended"));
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
    let answer!: (saved: ReturnType<typeof said>) => void;
    const reload = agent().reloadConversation("c1", () => new Promise((resolve) => (answer = resolve)));
    await act(() => agent().send("two"));
    let taken = true;
    await React.act(async () => {
      answer(said("one", "hi", "woke", "it ended"));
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
    const answers: Array<(saved: ReturnType<typeof said>) => void> = [];
    const reload = agent().reloadConversation("c1", () => new Promise((resolve) => answers.push(resolve)));
    await act(() => agent().send("two"));
    await act(() => {
      calls[1]!.handlers.onDone!(done);
      calls[1]!.close();
    });
    await act(() => answers[0]!(said("one", "hi", "woke", "it ended")));
    assert.deepEqual(texts(agent()).slice(0, 3), ["one", "hi", "two"]);
    const saved = said("one", "hi", "woke", "it ended", "two", "hi");
    await React.act(async () => {
      answers[1]!(saved);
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
      await agent().reloadConversation("c1", async () => wake);
    });
    assert.deepEqual(texts(agent()), ["one", "hi", BACKGROUND_WAKE, "it ended", "unsent", ""]);
    await React.act(async () => {
      await agent().reloadConversation("c1", async () => [...wake, ...said("unsent")]);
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
          getConversation: async () => (server.reads++, { messages: server.saved }),
          hideKickoffs: (m: unknown) => m,
          noteMissedReply: () => {},
        }) as unknown as (id: string) => Promise<boolean>,
      [reloadConversation],
    );
    const read = useOneReadAtATime(reload);
    useResyncOnTurnEnd(agent.busyConversationIds, resync);
    useReloadOnServerTurn(id, busy, working, rows, read);
    useFollowStartSteps(id, busy, rows, read);
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  let saves = 0;
  // The hook shows streamed text on the next frame.
  const frame = () => React.act(async () => new Promise((resolve) => setTimeout(resolve, 60)));
  const list = (activity: "idle" | "working", startMark: string | null = null) =>
    React.act(async () => {
      const rows = [{ id: "c1", activity, updatedAt: `${activity === "idle" ? ++saves : saves}`, startMark }];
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
      await React.act(async () => void (await agent().reloadConversation("c1", async () => saved)));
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
      await React.act(async () => void (await agent().reloadConversation("c1", async () => saved)));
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
      taken = await agent().reloadConversation("c1", async () => said("one", "hi"));
    });
    assert.equal(taken, false);
    assert.ok(agent().error);
    assert.deepEqual(texts(agent()).slice(0, 3), ["one", "hi", "two"]);
  } finally {
    await unmount();
  }
});

test("a turn sends its tagged models, and an edit and a retry send them again", async () => {
  const { agent, calls, act, unmount } = await mount();
  const modelTags = [{ value: "codex-cli/gpt", label: "GPT-6 · Codex" }];
  try {
    await act(() => agent().send("ask GPT-6", undefined, { modelTags }));
    assert.deepEqual(calls[0]!.req.model_tags, modelTags);
    assert.deepEqual(agent().messages[0]?.modelTags, modelTags);
    await act(() => {
      calls[0]!.handlers.onConversationMeta!({ conversation_id: "c1", title: "ask" });
      calls[0]!.handlers.onDone!(done);
    });
    await act(() => agent().editAndResend(0, "ask GPT-6 again"));
    assert.deepEqual(calls[1]!.req.model_tags, modelTags);
    await act(() => agent().retry());
    assert.deepEqual(calls[2]!.req.model_tags, modelTags);
  } finally {
    await unmount();
  }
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
