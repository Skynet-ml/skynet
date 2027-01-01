import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

// The real hook on the real stream reader: only the network and the modules that node cannot load are fakes.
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
    "export const localAgentEffort = () => null;" +
    "export class ModelNotSentError extends Error {}" +
    "export const localAgentModel = async () => null;" +
    "export const localModelRefusalMessage = () => null;" +
    "export const noteTurnRefusal = () => {};" +
    "export const useLocalStatus = () => ({});" +
    "export const hostCliCapabilities = () => null;" +
    "export const isHostCliModelId = () => false;" +
    "export const pickedCliAccount = () => undefined;" +
    "export const hostCliChatModes = () => ['supervised', 'auto_accept_edits', 'auto', 'full_access'];" +
    "export const hostCliTurnModel = (pick) => pick;",
  "@/features/settings":
    "export const composerSeed = () => ({ model: null, effort: null });" +
    "export const readPref = () => false;" +
    "export const rememberComposerPick = () => {};",
  "@/shared/lib/messages": "export const msg = (k) => k; export const formatMsg = (k) => k;",
  "@/shared/lib/i18n": "export const I18N_KEY = { BILLING_INSUFFICIENT_FUNDS: 'funds' }; export const tI18n = (k) => k;",
  "@/shared/lib/user-error": "export const knownErrorCodeMessage = () => undefined;",
  "@/shared/lib/runtime-locale": "export const getActiveLocale = () => 'en';",
  "@/shared/lib/model-catalog": "export const isSavedKeyPick = (pick) => !!pick && pick.includes('::');",
  "@/shared/lib/paired-may": "export const pairedMay = () => true;",
  "@/shared/lib/runtime-env":
    "export const isLocalMode = () => true; export const getRuntimeEnv = () => ({ apiUrl: 'http://api.test' });",
  "@/shared/lib/api":
    "export const webPicked = () => false;" +
    "export const apiUrl = (path) => path;" +
    "export const announceWalletChange = () => {};" +
    "export const postAgentSteer = async () => null;" +
    "export const withdrawAgentSteers = async () => null;" +
    "export const getApiAuthAccount = () => ''; export const fetchWithAuthRetry = (url, init) => globalThis.deletedChatFetch(url, init);",
  "../lib/chat-media": "export const deleteChatMedia = async () => {}; export const knownMedia = (id) => ({ id, name: `${id}.txt`, kind: 'document' });",
  "../lib/conversation-api": "export const loadConversation = async () => ({ detail: null });",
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
      return {
        shortCircuit: true,
        url: new URL("features/artifacts/lib/background-tasks.ts", src).href,
      };
    }
    const base = specifier.startsWith("@/")
      ? new URL(specifier.slice(2), src)
      : specifier.startsWith(".") &&
          !/\.tsx?$/.test(specifier) &&
          context.parentURL?.startsWith("file:")
        ? new URL(specifier, context.parentURL)
        : null;
    for (const ext of base ? [".ts", ".tsx", "/index.ts"] : []) {
      const url = new URL(base!.href + ext);
      if (existsSync(url)) return { shortCircuit: true, url: url.href };
    }
    return nextResolve(specifier, context);
  },
});

const { useGeneralistAgent } = await import("./use-generalist-agent.ts");
const { createRoot } = await import("react-dom/client");

// The backend's test of the delete compares the server's real stream with the same file.
const events = readFileSync(
  new URL("../../../../../backend/core/api/tests/deleted_chat_stream.sse", import.meta.url),
  "utf8",
).split(/(?<=\n\n)/);
const DELETED = events.at(-1)!;

interface Request {
  path: string;
  /** Send these events. */
  push: (text: string) => void;
  close: () => void;
}

/** Render the hook on a network whose agent streams the test feeds. */
async function mount() {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  const requests: Request[] = [];
  Object.assign(globalThis, {
    deletedChatFetch: async (url: string) => {
      const body = new ReadableStream<Uint8Array>({
        start(controller) {
          requests.push({
            path: new URL(url).pathname,
            push: (text) => controller.enqueue(new TextEncoder().encode(text)),
            close: () => controller.close(),
          });
        },
      });
      return new Response(body);
    },
  });
  const current: { agent: ReturnType<typeof useGeneralistAgent> | null } = { agent: null };
  function Probe() {
    current.agent = useGeneralistAgent({ wizardState: {} as never, trustMode: "supervised" });
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  await React.act(async () => root.render(React.createElement(Probe)));
  /** Run one step, and let the stream, the queue and the effects follow it. */
  const act = async (fn: () => unknown) => {
    await React.act(async () => void (await fn()));
    for (let i = 0; i < 3; i++) {
      await React.act(async () => void (await new Promise((resolve) => setTimeout(resolve, 5))));
    }
  };
  return {
    agent: () => current.agent!,
    requests,
    act,
    unmount: () => React.act(async () => root.unmount()),
  };
}

test("a chat that another page deletes ends here once, with its true state, and starts nothing", async () => {
  const { agent, requests, act, unmount } = await mount();
  try {
    await act(() => agent().send("slow"));
    await act(() => requests[0]!.push(events.slice(0, -1).join("")));
    const row = () => agent().messages.at(-1)!.toolCalls![0]!;
    assert.deepEqual([agent().status, row().status], ["streaming", "running"]);
    await act(() => agent().midTurn.queue("follow-up"));

    await act(() => {
      requests[0]!.push(DELETED);
      requests[0]!.close();
    });
    assert.equal(agent().status, "error");
    assert.equal(agent().error, "agent.tool.chat_tab.error.chat_not_found");
    assert.equal(agent().messages.at(-1)!.content, "partial");
    // As the server ends the work of a deleted chat: stopped, not failed and not lost.
    assert.deepEqual(
      [row().status, row().payload?.stopped, row().payload?.backgroundEnd],
      ["done", true, undefined],
    );
    assert.equal(agent().midTurn.paused, true);
    assert.deepEqual(
      agent().midTurn.queued.map((item) => item.text),
      ["follow-up"],
    );
    // The wizard's own turn does not start a new setup chat, and the user's own message still goes out.
    await act(() => assert.equal(agent().send("kickoff", undefined, { hidden: true }), false));
    assert.equal(requests.length, 1);
    await act(() => agent().send("mine"));
    assert.equal(requests.length, 2);
  } finally {
    await unmount();
  }
});

test("a turn whose stream closes with no end event is a lost connection on screen", async () => {
  const { agent, requests, act, unmount } = await mount();
  try {
    await act(() => agent().send("slow"));
    await act(() => {
      requests[0]!.push(events.slice(0, -1).join(""));
      requests[0]!.close();
    });
    const row = agent().messages.at(-1)!.toolCalls![0]!;
    assert.equal(agent().status, "error");
    assert.deepEqual(
      [row.status, row.payload?.backgroundEnd, row.payload?.backgroundReason],
      ["error", "lost", "connection_lost"],
    );
    assert.equal(requests.length, 1);
  } finally {
    await unmount();
  }
});

test("a /compact of a chat that another page deletes holds every send that waits", async () => {
  const { agent, requests, act, unmount } = await mount();
  try {
    for (const i of [0, 1]) {
      await act(() => agent().send(`turn ${i}`));
      await act(() => {
        requests[i]!.push(`${events[0]}event: done\ndata: {"assistant_message": "ok"}\n\n`);
        requests[i]!.close();
      });
    }
    assert.equal(agent().status, "done");
    await act(() => agent().compact(""));
    assert.match(requests[2]!.path, /compact$/);
    await act(() => agent().send("typed"));
    await act(() => agent().send("kickoff", undefined, { hidden: true }));
    await act(() => {
      requests[2]!.push(DELETED);
      requests[2]!.close();
    });
    assert.equal(agent().compacting, null);
    assert.equal(agent().error, "agent.tool.chat_tab.error.chat_not_found");
    assert.equal(agent().midTurn.paused, true);
    assert.equal(requests.length, 3);
  } finally {
    await unmount();
  }
});
