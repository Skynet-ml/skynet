import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { registerHooks } from "node:module";
import { test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

const stubs: Record<string, string> = {
  "../lib/engine-turns":
    "export const engineSteerChannel = (_key, other) => other;" +
    "export const onEngine = () => globalThis.engineChats === true; export const isEngineTurn = () => globalThis.engineChats === true;",
  "../lib/engine-tool-cards": "export const followToolCards = () => () => {}; export const isToolCard = () => false;",
  "./use-worktree-setup": "export const settledWorkspace = async (workspace) => workspace;",
  "react-toastify":
    "export const toast = { info(text) { globalThis.infoTestToasts?.push(text); }, error() {} };",
  "@/features/local-runtime":
    "export const localAgentEffort = () => null;" +
    "export class ModelNotSentError extends Error {}" +
    "export const localAgentModel = async (pick) => globalThis.cliModel ?? pick;" +
    "export const localModelRefusalMessage = () => null;" +
    "export const noteTurnRefusal = () => {};" +
    "export const pickedCliAccount = (picks, model) => picks[model?.split('/')[0]];" +
    "export const useLocalStatus = () => ({});" +
    "export const hostCliCapabilities = () => globalThis.cliCaps ?? null;" +
    "export const hostCliChatModes = () => ['supervised', 'auto_accept_edits', 'auto', 'full_access'];" +
    "export const isHostCliModelId = () => false;" +
    "export const hostCliTurnModel = (pick) => pick;",
  "@/features/settings":
    "export const composerSeed = () => ({ model: null, effort: null });" +
    "export const readPref = () => false;" +
    "export const rememberComposerPick = () => {};",
  "@/shared/lib/messages": "export const msg = (k) => k; export const formatMsg = (k) => k;",
  "@/shared/lib/i18n": "export const I18N_KEY = { BILLING_INSUFFICIENT_FUNDS: 'funds', AGENT_CLI_NO_PLAN_MODE: 'agent.cli.no_plan_mode' }; export const tI18n = (k) => k;",
  "@/shared/lib/user-error":
    "export const knownErrorCodeMessage = (c, p) => (c === 'agent.cli.updating' ? `${c}:${p?.cli}` : undefined);",
  "@/shared/lib/runtime-locale": "export const getActiveLocale = () => 'en';",
  "@/shared/lib/model-catalog": "export const isSavedKeyPick = (pick) => !!pick && pick.includes('::');",
  "@/shared/lib/runtime-env": "export const isLocalMode = () => true;",
  "@/shared/lib/api":
    "export const webPicked = () => false;" +
    "export const postAgentSteer = async () => null;" +
    "export const withdrawAgentSteers = async () => null;",
  "../lib/stream":
    "export const streamGeneralistAgent = (req, handlers) => new Promise((resolve) =>" +
    " globalThis.agentTestCalls.push({ req, handlers, close: resolve }));" +
    "export const streamCompaction = (req, handlers) => new Promise((resolve) =>" +
    " globalThis.compactTestCalls.push({ req, handlers, close: resolve }));" +
    "export const confirmGeneralistApproval = async () => true;" +
    "export const submitUserInput = async () => 'sent';" +
    "export const stopCliSubagent = async () => 'cancelled';" +
    "export const stopTurn = async () => {};" +
    "export const prewarmHostCli = async () => {};",
  "../lib/chat-media":
    "export const deleteChatMedia = async (id) => void globalThis.deletedTestMedia?.push(id); export const knownMedia = () => undefined;",
  "../lib/conversation-api":
    "export const loadConversation = async (id) => {" +
    " globalThis.loadTestCalls?.push(id);" +
    " if (globalThis.loadTestFails) { globalThis.loadTestFails--; throw new Error('offline'); }" +
    " return { detail: globalThis.loadTestDetail ?? null }; };",
};
const src = new URL("../../../", import.meta.url);
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (stubs[specifier]) {
      return {
        shortCircuit: true,
        url: `data:text/javascript,${encodeURIComponent(stubs[specifier])}`,
      };
    }
    // The hook takes only these helpers from the tab, which node cannot load as a .tsx file.
    if (specifier === "@/features/artifacts/tabs/subagents-tab") {
      return { shortCircuit: true, url: new URL("features/artifacts/lib/background-tasks.ts", src).href };
    }
    const base = specifier.startsWith("@/")
      ? new URL(specifier.slice(2), src)
      : specifier.startsWith(".") &&
          !/\.tsx?$/.test(specifier) &&
          context.parentURL?.startsWith("file:")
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

const { useGeneralistAgent } = await import("./use-generalist-agent.ts");
const { createRoot } = await import("react-dom/client");

// A send during a manual /compact waits in the chat's queue (Gilad, 2026-11-12).

interface Call {
  req: Record<string, unknown>;
  handlers: Record<string, (...args: unknown[]) => void> & { signal: AbortSignal };
  close: () => void;
}
type Agent = ReturnType<typeof useGeneralistAgent>;

/** Render the hook with a chat of two finished exchanges, ready for /compact. */
async function mountChat() {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  const calls: Call[] = [];
  const compacts: Call[] = [];
  Object.assign(globalThis, { agentTestCalls: calls, compactTestCalls: compacts });
  const agent: { current: Agent | null } = { current: null };
  function Probe() {
    agent.current = useGeneralistAgent({ wizardState: {} as never, trustMode: "supervised" });
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  await React.act(async () => root.render(React.createElement(Probe)));
  const act = (fn: () => void | Promise<void>) => React.act(async () => void (await fn()));
  const done = (text: string) => ({
    assistant_message: text,
    model: null,
    served_model: null,
    stats: null,
  });
  for (const [i, text] of ["one", "two"].entries()) {
    await act(() => agent.current!.send(text));
    await act(() => {
      calls[i]!.handlers.onConversationMeta!({
        conversation_id: "c1",
        title: null,
        user_message_id: 10 + i,
      });
      calls[i]!.handlers.onMessagePatch!(`re ${text}`);
      calls[i]!.handlers.onDone!(done(`re ${text}`));
      calls[i]!.close();
    });
  }
  return {
    agent: () => agent.current!,
    calls,
    compacts,
    act,
    unmount: () => React.act(async () => root.unmount()),
  };
}

/** Let the queue's microtask pump and the hook's effects run. */
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

test("a send during /compact is queued, keeps the compaction, and runs as the next turn after it", async () => {
  const { agent, calls, compacts, act, unmount } = await mountChat();
  try {
    await act(() => agent().compact(""));
    await act(settle);
    assert.equal(compacts.length, 1);
    assert.equal(agent().compacting?.reason, "manual");

    await act(() => agent().send("three"));
    await act(settle);
    // The compaction's own progress re-renders the chat; the message still waits.
    await act(() => compacts[0]!.handlers.onCompactionStart!({ summarizedTurns: 2 }));
    await act(settle);
    assert.equal(compacts[0]!.handlers.signal.aborted, false);
    assert.equal(calls.length, 2);
    assert.deepEqual(
      agent().midTurn.queued.map((item) => item.text),
      ["three"],
    );

    await act(() => compacts[0]!.close());
    await act(settle);
    await act(settle);
    assert.equal(agent().compacting, null);
    assert.equal(calls.length, 3);
    assert.equal(calls[2]!.req.user_message, "three");
    assert.deepEqual(agent().midTurn.queued, []);
  } finally {
    await unmount();
  }
});

for (const [name, fail] of [
  ["an error", (h: Call["handlers"]) => h.onError!("boom")],
  ["nothing to compact", (h: Call["handlers"]) => h.onError!("nothing", "nothing_to_compact")],
  ["a failed summary call", (h: Call["handlers"]) => h.onCompactionError!({ cents: null })],
] as const) {
  test(`a send queued during /compact still runs when the compaction ends in ${name}`, async () => {
    const { agent, calls, compacts, act, unmount } = await mountChat();
    try {
      await act(() => agent().compact(""));
      await act(settle);
      await act(() => agent().send("three"));
      await act(() => {
        fail(compacts[0]!.handlers);
        compacts[0]!.close();
      });
      await act(settle);
      await act(settle);
      assert.equal(calls.length, 3);
      assert.equal(calls[2]!.req.user_message, "three");
    } finally {
      await unmount();
    }
  });
}

test("a send with only file originals during /compact queues its text and deletes the originals", async () => {
  const { agent, compacts, act, unmount } = await mountChat();
  const deleted: string[] = [];
  Object.assign(globalThis, { deletedTestMedia: deleted });
  try {
    await act(() => agent().compact(""));
    await act(settle);
    assert.equal(compacts.length, 1);
    let sent: boolean | null = null;
    const media = [{ id: "d-1", name: "brief.pdf", kind: "document" as const, url: "" }];
    await act(() => {
      sent = agent().send("read this", undefined, { media });
    });
    await act(settle);
    // The queue holds text only, so no message names the original: it goes now.
    assert.equal(sent, true);
    assert.deepEqual(
      agent().midTurn.queued.map((item) => item.text),
      ["read this"],
    );
    assert.deepEqual(deleted, ["d-1"]);
  } finally {
    Object.assign(globalThis, { deletedTestMedia: undefined });
    await unmount();
  }
});

test("a send with files during /compact is refused, so the composer keeps the files", async () => {
  const { agent, calls, compacts, act, unmount } = await mountChat();
  try {
    await act(() => agent().compact(""));
    await act(settle);
    let sent: boolean | null = null;
    const media = [{ id: "m-1", name: "shot.png", kind: "image" as const, url: "" }];
    await act(() => {
      sent = agent().send("look", undefined, { media });
    });
    await act(settle);
    assert.equal(sent, false);
    assert.deepEqual(agent().midTurn.queued, []);

    await act(() => compacts[0]!.close());
    await act(settle);
    await act(() => {
      sent = agent().send("look", undefined, { media });
    });
    assert.equal(sent, true);
    assert.equal(calls.length, 3);
    assert.deepEqual(calls[2]!.req.media_ids, ["m-1"]);
  } finally {
    await unmount();
  }
});

test("a stop during /compact holds the queued message, as after a stopped turn", async () => {
  const { agent, calls, compacts, act, unmount } = await mountChat();
  try {
    await act(() => agent().compact(""));
    await act(settle);
    await act(() => agent().send("three"));
    await act(() => agent().stop());
    await act(settle);
    assert.equal(compacts[0]!.handlers.signal.aborted, true);
    assert.equal(calls.length, 2);
    assert.equal(agent().midTurn.paused, true);
    assert.deepEqual(
      agent().midTurn.queued.map((item) => item.text),
      ["three"],
    );
  } finally {
    await unmount();
  }
});

test("an edit of an earlier message during /compact still cancels the compaction", async () => {
  const { agent, calls, compacts, act, unmount } = await mountChat();
  try {
    await act(() => agent().compact(""));
    await act(settle);
    await act(() => agent().editAndResend(0, "one, edited"));
    assert.equal(compacts[0]!.handlers.signal.aborted, true);
    assert.equal(calls.length, 3);
    assert.equal(calls[2]!.req.user_message, "one, edited");
    assert.equal(agent().compacting, null);
  } finally {
    await unmount();
  }
});

const editTag = {
  value: "codex-cli/gpt",
  label: "GPT · Codex",
  effort: "high",
  at: [[5, 14]] as const,
};
const editImage = { id: "old", name: "old.png", kind: "image" as const, url: "/i" };
const editKinds = {
  text: {},
  image: { media: [editImage] },
  tag: {},
  dataset: { override: { staged_dataset_id: "staged" } as never },
};
// A managed model, a model on the user's own key, and a CLI of this Mac.
for (const model of ["openai/gpt-5", "custom/mine/gpt", "codex-cli/gpt"]) {
  for (const running of [false, true]) {
    for (const [kind, options] of Object.entries(editKinds)) {
      const tags = kind === "tag" ? [editTag] : undefined;
      const text = kind === "tag" ? "one, @GPT\u00a0High" : "one, edited";
      test(`an edit with ${kind} on ${model} is sent once, whole, ${running ? "during" : "without"} a /compact`, async () => {
        const { agent, calls, compacts, act, unmount } = await mountChat();
        try {
          if (running) await act(() => agent().compact(""));
          await act(settle);
          await act(() => agent().setModel(model));
          let accepted: boolean | void = false;
          await act(() => {
            accepted = agent().editAndResend(0, text, tags, options);
          });
          assert.notEqual(accepted, false);
          // The cut-off summary call ends late; it must start nothing.
          await act(() => compacts[0]?.close());
          await act(settle);
          assert.equal(compacts.length, running ? 1 : 0);
          if (running) assert.equal(compacts[0]!.handlers.signal.aborted, true);
          assert.equal(calls.length, 3);
          const { req } = calls[2]!;
          assert.equal(req.user_message, text);
          assert.equal(req.model, model);
          assert.deepEqual(req.chat_history, []);
          assert.deepEqual(req.media_ids, kind === "image" ? ["old"] : undefined);
          assert.deepEqual(req.model_tags, tags);
          assert.equal(
            (req.wizard_state as Record<string, unknown>).staged_dataset_id,
            kind === "dataset" ? "staged" : undefined,
          );
          assert.deepEqual(agent().midTurn.queued, []);
        } finally {
          await unmount();
        }
      });
    }
  }
}

test("a message sent during a threshold compaction goes into the turn's queue and runs after the turn", async () => {
  const { agent, calls, act, unmount } = await mountChat();
  try {
    await act(() => agent().send("three"));
    await act(() =>
      calls[2]!.handlers.onCompactionStart!({ reason: "threshold", summarizedTurns: 2 }),
    );
    assert.equal(agent().compacting?.reason, "threshold");

    // While a turn streams, the composer sends through the mid-turn queue.
    await act(() => agent().midTurn.queue("four"));
    await act(settle);
    assert.equal(calls.length, 3);
    assert.deepEqual(
      agent().midTurn.queued.map((item) => item.text),
      ["four"],
    );

    await act(() => {
      calls[2]!.handlers.onDone!({
        assistant_message: "re three",
        model: null,
        served_model: null,
        stats: null,
      });
      calls[2]!.close();
    });
    await act(settle);
    await act(settle);
    assert.equal(calls.length, 4);
    assert.equal(calls[3]!.req.user_message, "four");
  } finally {
    await unmount();
  }
});

test("a hidden send during /compact keeps the compaction and runs as a hidden turn after it", async () => {
  const { agent, calls, compacts, act, unmount } = await mountChat();
  try {
    await act(() => agent().compact(""));
    await act(settle);
    await act(() => agent().send("kickoff", undefined, { hidden: true }));
    await act(settle);
    assert.equal(compacts[0]!.handlers.signal.aborted, false);
    assert.equal(agent().compacting?.reason, "manual");
    assert.equal(calls.length, 2);
    // Not in the user's queue: the user must not edit or drop a wizard request.
    assert.deepEqual(agent().midTurn.queued, []);

    await act(() => compacts[0]!.close());
    await act(settle);
    assert.equal(calls.length, 3);
    assert.equal(calls[2]!.req.user_message, "kickoff");
    assert.equal(agent().messages.at(-2)?.hidden, true);
  } finally {
    await unmount();
  }
});

test("a stop during /compact drops the hidden send that waited for it", async () => {
  const { agent, calls, compacts, act, unmount } = await mountChat();
  try {
    await act(() => agent().compact(""));
    await act(settle);
    await act(() => agent().send("kickoff", undefined, { hidden: true }));
    await act(() => agent().stop());
    // The aborted stream still ends; its end must not send the held message.
    await act(() => compacts[0]!.close());
    await act(settle);
    assert.equal(calls.length, 2);
  } finally {
    await unmount();
  }
});

test("a chat in /compact counts as busy, so a new chat does not drop it", async () => {
  const { agent, compacts, act, unmount } = await mountChat();
  try {
    await act(() => agent().compact(""));
    await act(settle);
    const id = agent().conversationId!;
    assert.equal(agent().busyConversationIds.has(id), true);
    await act(() => agent().newSession());
    await act(settle);
    assert.equal(agent().backgroundBusyCount, 1);
    assert.equal(compacts[0]!.handlers.signal.aborted, false);
    assert.equal(agent().activateConversation(id), true);
  } finally {
    await unmount();
  }
});

test("an edit that cancels /compact reads the saved cost when its turn ends", async () => {
  const { agent, calls, act, unmount } = await mountChat();
  const loads: string[] = [];
  Object.assign(globalThis, { loadTestCalls: loads });
  try {
    await act(() => agent().compact(""));
    await act(settle);
    const id = agent().conversationId!;
    await act(() => agent().editAndResend(0, "one, edited"));
    await act(settle);
    assert.deepEqual(loads, []);
    await act(() => {
      calls[2]!.handlers.onDone!({
        assistant_message: "re edited",
        model: null,
        served_model: null,
        stats: null,
      });
      calls[2]!.close();
    });
    await act(settle);
    assert.deepEqual(loads, [id]);
  } finally {
    Object.assign(globalThis, { loadTestCalls: undefined });
    await unmount();
  }
});

/** Run /compact to its end with a summary that keeps the latest exchange. */
async function compactKeepingLast(chat: Awaited<ReturnType<typeof mountChat>>) {
  const { agent, compacts, act } = chat;
  await act(() => agent().compact(""));
  await act(settle);
  await act(() => {
    compacts[0]!.handlers.onCompaction!({ summary: "S", reason: "manual", kept_turns: 2 });
    compacts[0]!.close();
  });
  await act(settle);
  assert.equal(agent().messages[2]?.compaction?.summary, "S");
}

for (const [name, rerun] of [
  ["a regenerate", (a: Agent) => a.editAndResend(2, "two")],
  ["an edit", (a: Agent) => a.editAndResend(2, "two, edited")],
  ["a retry", (a: Agent) => a.retry()],
] as const) {
  test(`${name} of the message that holds a compaction keeps it on the new message`, async () => {
    const chat = await mountChat();
    const { agent, calls, act, unmount } = chat;
    try {
      await compactKeepingLast(chat);
      await act(() => rerun(agent()));
      await act(settle);
      assert.equal(calls.length, 3);
      assert.equal(calls[2]!.req.compaction_summary, "S");
      assert.deepEqual(calls[2]!.req.chat_history, []);
      assert.equal(agent().messages[2]?.compaction?.summary, "S");
    } finally {
      await unmount();
    }
  });
}

test("the end of a stopped /compact keeps the hidden send of a newer /compact", async () => {
  const { agent, calls, compacts, act, unmount } = await mountChat();
  try {
    await act(() => agent().compact(""));
    await act(settle);
    await act(() => agent().stop());
    await act(() => agent().compact(""));
    await act(settle);
    assert.equal(compacts.length, 2);
    await act(() => agent().send("kickoff", undefined, { hidden: true }));
    await act(() => compacts[0]!.close());
    await act(settle);
    await act(() => compacts[1]!.close());
    await act(settle);
    assert.equal(calls.length, 3);
    assert.equal(calls[2]!.req.user_message, "kickoff");
  } finally {
    await unmount();
  }
});

test("a stop drops the held hidden send, so a later /compact does not run it", async () => {
  const { agent, calls, compacts, act, unmount } = await mountChat();
  try {
    await act(() => agent().compact(""));
    await act(settle);
    await act(() => agent().send("kickoff", undefined, { hidden: true }));
    await act(() => agent().stop());
    await act(() => compacts[0]!.close());
    await act(() => agent().compact(""));
    await act(settle);
    await act(() => compacts[1]!.close());
    await act(settle);
    assert.equal(calls.length, 2);
  } finally {
    await unmount();
  }
});

test("a failed cost read after an edit reads again when the next turn ends", async () => {
  const { agent, calls, act, unmount } = await mountChat();
  const loads: string[] = [];
  Object.assign(globalThis, {
    loadTestCalls: loads,
    loadTestFails: 1,
    loadTestDetail: { messages: [] },
  });
  const finish = (i: number) =>
    act(() => {
      calls[i]!.handlers.onDone!({
        assistant_message: `re ${i}`,
        model: null,
        served_model: null,
        stats: null,
      });
      calls[i]!.close();
    });
  try {
    await act(() => agent().compact(""));
    await act(settle);
    const id = agent().conversationId!;
    await act(() => agent().editAndResend(0, "one, edited"));
    await finish(2);
    await act(settle);
    assert.deepEqual(loads, [id]);
    await act(() => agent().send("next"));
    await finish(3);
    await act(settle);
    assert.deepEqual(loads, [id, id]);
    await act(() => agent().send("after"));
    await finish(4);
    await act(settle);
    assert.deepEqual(loads, [id, id]);
  } finally {
    Object.assign(globalThis, {
      loadTestCalls: undefined,
      loadTestFails: 0,
      loadTestDetail: undefined,
    });
    await unmount();
  }
});

/** End the turn of agent call `i` with a plain reply. */
function finishCall(chat: Awaited<ReturnType<typeof mountChat>>, i: number) {
  return chat.act(() => {
    chat.calls[i]!.handlers.onDone!({
      assistant_message: `re ${i}`,
      model: null,
      served_model: null,
      stats: null,
    });
    chat.calls[i]!.close();
  });
}

test("a hidden send during /compact keeps the plan mode that it was sent in", async () => {
  Object.assign(globalThis, { cliCaps: new Set(["plan_mode"]), cliModel: "cli" });
  const { agent, calls, compacts, act, unmount } = await mountChat();
  try {
    await act(() => agent().compact(""));
    await act(settle);
    await act(() => agent().setInteractionMode("plan"));
    await act(() => agent().send("back", undefined, { hidden: true }));
    await act(() => agent().setInteractionMode("default"));
    await act(() => compacts[0]!.close());
    await act(settle);
    assert.equal(calls[2]!.req.user_message, "back");
    assert.equal(calls[2]!.req.interaction_mode, "plan");
  } finally {
    Object.assign(globalThis, { cliCaps: undefined, cliModel: undefined });
    await unmount();
  }
});

for (const edited of [false, true]) {
  test(`a hidden plan send held by /compact${edited ? " and an edit" : ""} fails in the open with no plan mode`, async () => {
    Object.assign(globalThis, { cliCaps: new Set(["plan_mode", "rollback"]), cliModel: "cli" });
    const chat = await mountChat();
    const { agent, calls, compacts, act, unmount } = chat;
    try {
      await act(() => agent().compact(""));
      await act(settle);
      await act(() => agent().setInteractionMode("plan"));
      await act(() => agent().send("back", undefined, { hidden: true }));
      await act(() => agent().setInteractionMode("default"));
      if (edited) await act(() => agent().editAndResend(0, "one, edited"));
      await act(settle);
      Object.assign(globalThis, { cliCaps: new Set(["rollback"]) });
      await act(() => compacts[0]!.close());
      if (edited) await finishCall(chat, 2);
      await act(settle);
      assert.equal(calls.length, edited ? 3 : 2);
      assert.equal(agent().error, "agent.cli.no_plan_mode");
      assert.equal(agent().midTurn.paused, false);
      await act(() => agent().send("next"));
      await act(settle);
      assert.equal(calls.at(-1)!.req.user_message, "next");
    } finally {
      Object.assign(globalThis, { cliCaps: undefined, cliModel: undefined });
      await unmount();
    }
  });
}

test("a hidden send that an edit carries past /compact keeps the plan mode that it was sent in", async () => {
  Object.assign(globalThis, { cliCaps: new Set(["plan_mode", "rollback"]), cliModel: "cli" });
  const chat = await mountChat();
  const { agent, calls, compacts, act, unmount } = chat;
  try {
    await act(() => agent().compact(""));
    await act(settle);
    await act(() => agent().setInteractionMode("plan"));
    await act(() => agent().send("back", undefined, { hidden: true }));
    await act(() => agent().setInteractionMode("default"));
    await act(() => agent().editAndResend(0, "one, edited"));
    await act(() => compacts[0]!.close());
    await act(settle);
    await finishCall(chat, 2);
    await act(settle);
    assert.equal(calls[3]!.req.user_message, "back");
    assert.equal(calls[3]!.req.interaction_mode, "plan");
  } finally {
    Object.assign(globalThis, { cliCaps: undefined, cliModel: undefined });
    await unmount();
  }
});

test("an edit during /compact keeps the held hidden send and runs it after the edited turn", async () => {
  const chat = await mountChat();
  const { agent, calls, compacts, act, unmount } = chat;
  try {
    await act(() => agent().compact(""));
    await act(settle);
    await act(() => agent().send("back", undefined, { hidden: true }));
    await act(() => agent().editAndResend(0, "one, edited"));
    assert.equal(compacts[0]!.handlers.signal.aborted, true);
    await act(() => compacts[0]!.close());
    await act(settle);
    assert.equal(calls.length, 3);
    assert.equal(calls[2]!.req.user_message, "one, edited");

    await finishCall(chat, 2);
    await act(settle);
    assert.equal(calls.length, 4);
    assert.equal(calls[3]!.req.user_message, "back");
    assert.equal(agent().messages.at(-2)?.hidden, true);
  } finally {
    await unmount();
  }
});

test("a stop after an edit during /compact drops the held hidden send", async () => {
  const chat = await mountChat();
  const { agent, calls, compacts, act, unmount } = chat;
  try {
    await act(() => agent().compact(""));
    await act(settle);
    await act(() => agent().send("back", undefined, { hidden: true }));
    await act(() => agent().editAndResend(0, "one, edited"));
    await act(() => compacts[0]!.close());
    await act(() => agent().stop());
    await act(() => calls[2]!.close());
    await act(settle);
    await act(settle);
    assert.equal(calls.length, 3);
  } finally {
    await unmount();
  }
});

test("the end of /compact runs the held hidden send before the user's queued message", async () => {
  const chat = await mountChat();
  const { agent, calls, compacts, act, unmount } = chat;
  try {
    await act(() => agent().compact(""));
    await act(settle);
    await act(() => agent().send("three"));
    await act(() => agent().send("back", undefined, { hidden: true }));
    await act(() => compacts[0]!.close());
    await act(settle);
    await act(settle);
    assert.equal(calls.length, 3);
    assert.equal(calls[2]!.req.user_message, "back");
    assert.deepEqual(
      agent().midTurn.queued.map((item) => item.text),
      ["three"],
    );

    await finishCall(chat, 2);
    await act(settle);
    await act(settle);
    assert.equal(calls.length, 4);
    assert.equal(calls[3]!.req.user_message, "three");
  } finally {
    await unmount();
  }
});

test("a /compact hides the context usage, because its after count is an estimate", async () => {
  const chat = await mountChat();
  const { agent, calls, compacts, act, unmount } = chat;
  try {
    await act(() => agent().send("three"));
    await act(() =>
      calls[2]!.handlers.onContextUsage!({
        usedTokens: 160_000,
        contextWindow: 200_000,
        inputTokens: 150_000,
        cachedInputTokens: 120_000,
        outputTokens: 10_000,
        costUsd: 0.42,
        rows: [
          { id: "system_prompt", tokens: 5_000 },
          { id: "messages", tokens: 155_000 },
        ],
      }),
    );
    await finishCall(chat, 2);
    await act(settle);
    assert.equal(agent().contextUsage?.usedTokens, 160_000);
    await act(() => agent().compact(""));
    await act(settle);
    await act(() =>
      compacts[0]!.handlers.onCompaction!({
        summary: "short",
        reason: "manual",
        summarized_turns: 1,
        kept_turns: 1,
        tokens_before: 172_000,
        tokens_after: 20_000,
      }),
    );
    assert.equal(agent().contextUsage, null);
    // The marker shows the backend's saved counts, so it shows the same numbers after a reload.
    const marked = agent().messages.find((m) => m.compaction)?.compaction;
    assert.equal(marked?.tokensBefore, 172_000);
    assert.equal(marked?.tokensAfter, 20_000);
    await act(() => compacts[0]!.close());
    await act(settle);
    assert.equal(agent().contextUsage, null);
  } finally {
    await unmount();
  }
});

test("a threshold compaction in a turn keeps the backend's before count, not the ring's total", async () => {
  const chat = await mountChat();
  const { agent, calls, act, unmount } = chat;
  try {
    await act(() => agent().send("three"));
    await act(() =>
      calls[2]!.handlers.onContextUsage!({
        usedTokens: 80_000,
        contextWindow: 200_000,
        inputTokens: 78_000,
        cachedInputTokens: null,
        outputTokens: 2_000,
        costUsd: null,
      }),
    );
    await finishCall(chat, 2);
    await act(settle);
    assert.equal(agent().contextUsage?.usedTokens, 80_000);

    await act(() => agent().send("four"));
    await act(() =>
      calls[3]!.handlers.onCompaction!({
        summary: "short",
        reason: "threshold",
        summarized_turns: 2,
        kept_turns: 1,
        tokens_before: 172_000,
        tokens_after: 135_000,
      }),
    );
    const marked = agent().messages.find((m) => m.compaction)?.compaction;
    assert.equal(marked?.tokensBefore, 172_000);
    assert.equal(marked?.tokensAfter, 135_000);
  } finally {
    await unmount();
  }
});

test("after a /compact, the next context report shows as usual", async () => {
  const chat = await mountChat();
  const { agent, calls, compacts, act, unmount } = chat;
  try {
    await act(() => agent().send("three"));
    await act(() =>
      calls[2]!.handlers.onContextUsage!({
        usedTokens: 160_000,
        contextWindow: 200_000,
        inputTokens: 150_000,
        cachedInputTokens: null,
        outputTokens: 10_000,
        costUsd: null,
      }),
    );
    await finishCall(chat, 2);
    await act(settle);
    await act(() => agent().compact(""));
    await act(settle);
    await act(() =>
      compacts[0]!.handlers.onCompaction!({
        summary: "short",
        reason: "manual",
        summarized_turns: 1,
        kept_turns: 1,
        tokens_before: 160_000,
        tokens_after: 12_000,
      }),
    );
    await act(() => compacts[0]!.close());
    await act(settle);
    assert.equal(agent().contextUsage, null);

    await act(() => agent().send("four"));
    const next = calls.length - 1;
    const report = {
      usedTokens: 30_000,
      contextWindow: 200_000,
      inputTokens: 28_000,
      cachedInputTokens: null,
      outputTokens: 2_000,
      costUsd: 0.01,
      rows: [
        { id: "system_prompt", tokens: 5_000 },
        { id: "messages", tokens: 25_000 },
      ],
    };
    await act(() => calls[next]!.handlers.onContextUsage!(report));
    assert.deepEqual(agent().contextUsage, report);
  } finally {
    await unmount();
  }
});

for (const end of ["onCliCompaction", "onCompactionError"] as const) {
  test(`a CLI's own compaction shows while it runs and clears on ${end}`, async () => {
    const { agent, calls, act, unmount } = await mountChat();
    try {
      await act(() => agent().send("three"));
      const { handlers } = calls[2]!;
      await act(() => handlers.onCompactionStart!({ reason: "threshold", summarizedTurns: null }));
      assert.equal(agent().compacting?.reason, "threshold");
      await act(() => handlers[end]!({ cents: null }));
      assert.equal(agent().compacting, null);
    } finally {
      await unmount();
    }
  });
}

/** Start a third reply and type /compact while it streams. */
async function compactDuringReply(chat: Awaited<ReturnType<typeof mountChat>>) {
  const { agent, compacts, act } = chat;
  await act(() => agent().send("three"));
  await act(settle);
  await act(() => agent().compact("keep names"));
  await act(settle);
  assert.equal(compacts.length, 0, "the reply still runs");
}
const reply = { assistant_message: "re three", model: null, served_model: null, stats: null };

test("a /compact during a reply says that it waits, and runs when the reply ends", async () => {
  const chat = await mountChat();
  const { agent, calls, compacts, act, unmount } = chat;
  const toasts: string[] = [];
  Object.assign(globalThis, { infoTestToasts: toasts });
  try {
    await compactDuringReply(chat);
    assert.deepEqual(toasts, ["agent.pending.queued"]);
    assert.equal(calls[2]!.handlers.signal.aborted, false);
    await act(() => {
      calls[2]!.handlers.onDone!(reply);
      calls[2]!.close();
    });
    await act(settle);
    assert.equal(compacts.length, 1);
    assert.equal(compacts[0]!.req.instructions, "keep names");
    await act(() => compacts[0]!.close());
    await act(settle);
    assert.equal(compacts.length, 1, "it runs once");
    assert.equal(agent().compacting, null);
  } finally {
    Object.assign(globalThis, { infoTestToasts: undefined });
    await unmount();
  }
});

test("a message queued with a /compact during a reply runs too, after it", async () => {
  const chat = await mountChat();
  const { agent, calls, compacts, act, unmount } = chat;
  try {
    await compactDuringReply(chat);
    await act(() => agent().midTurn.queue("four"));
    await act(() => {
      calls[2]!.handlers.onDone!(reply);
      calls[2]!.close();
    });
    await act(settle);
    assert.equal(compacts.length, 1);
    assert.equal(compacts[0]!.handlers.signal.aborted, false);
    assert.equal(calls.length, 3);
    await act(() => compacts[0]!.close());
    await act(settle);
    await act(settle);
    assert.equal(calls[3]?.req.user_message, "four");
  } finally {
    await unmount();
  }
});

test("a stop drops a /compact that waits for the reply", async () => {
  const chat = await mountChat();
  const { agent, compacts, act, unmount } = chat;
  try {
    await compactDuringReply(chat);
    await act(() => agent().stop());
    await act(settle);
    assert.equal(compacts.length, 0);
  } finally {
    await unmount();
  }
});
