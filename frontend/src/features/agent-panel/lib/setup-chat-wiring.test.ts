import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import ts from "typescript";

import { registerHooks } from "node:module";

import { show, written } from "../../../shared/ui/agent/__fixtures__/written.ts";
import { asMessage, asWritten, changed, NO_PARTS, type Message } from "../../../shared/ui/agent/model-parts.ts";

// screen-agent.ts imports its neighbours the way the app's bundler resolves
// them; the plain node runner needs the file paths.
const screenAgentUrl = new URL("./screen-agent.ts", import.meta.url).href;
const srcUrl = new URL("../../../", import.meta.url);
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (context.parentURL === screenAgentUrl && !specifier.endsWith(".ts")) {
      const url = specifier.startsWith("@/")
        ? new URL(`${specifier.slice(2)}.ts`, srcUrl)
        : new URL(`${specifier}.ts`, screenAgentUrl);
      return { shortCircuit: true, url: url.href };
    }
    const base = specifier.startsWith("@/")
      ? new URL(specifier.slice(2), srcUrl)
      : specifier.startsWith("./") && context.parentURL?.includes("/shared/")
        ? new URL(specifier, context.parentURL)
        : null;
    if (base && !/\.[a-z]+$/.test(base.pathname))
      return { shortCircuit: true, url: `${base.href}.ts` };
    return nextResolve(specifier, context);
  },
});

const {
  SCREEN_KICKOFF,
  SETUP_CHAT_KEY,
  encodeSetupChat,
  decodeSetupChat,
  storedKickedScreens,
  newSetupChatStart,
  opensWithKickoff,
  setupChatLedger,
  adoptedSetupChatId,
  isSavedSetupChat,
  setupChatUnchanged,
  newSetupChatId,
  hideKickoffs,
  setupChatGone,
  unansweredTurn,
  keepHiddenTurns,
  backRequest,
  BACKGROUND_WAKE,
  opensSetup,
  handedOverSetupChat,
  reachedReturnScreen,
  setupTurnFollows,
  parseScreenNav,
  FORM_TOOLS,
  SCREEN_MOVE_TOOLS,
} = await import("./screen-agent.ts");
const { moveTags, tagsAfter } = await import("../../../shared/ui/agent/model-tags.ts");
const { SteerQueue } = await import("../../../shared/ui/agent/steer-queue.ts");
const { carriesPicks, withLatePicks } = await import("./user-input.ts");
type UserInputRequestPayload = import("./types").UserInputRequestPayload;

const hook = "src/features/agent-panel/hooks/use-generalist-agent.ts";
const panel = "src/features/agent-panel/components/GeneralistPanel.tsx";
const composeTurnFile = "src/features/agent-panel/hooks/compose-turn.ts";
const wizard = "src/features/submit/hooks/use-unified-wizard.tsx";
const conversationApi = "src/features/agent-panel/lib/conversation-api.ts";

function source(file: string): string {
  return readFileSync(new URL(`../../../../${file}`, import.meta.url), "utf8");
}

// The tests read the same few files again and again, and a parse of the panel is slow.
const trees = new Map<string, ts.SourceFile>();

function parsed(file: string): ts.SourceFile {
  let tree = trees.get(file);
  if (!tree) {
    tree = ts.createSourceFile(file, source(file), ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
    trees.set(file, tree);
  }
  return tree;
}

// Evaluate the value that a file gives to a JSX prop.
function jsxProp(file: string, name: string, context: Record<string, unknown>): any {
  const tree = parsed(file);
  const values: string[] = [];
  const visit = (node: ts.Node) => {
    if (ts.isJsxAttribute(node) && node.name.getText(tree) === name) {
      const value = node.initializer;
      if (value && ts.isJsxExpression(value) && value.expression) values.push(value.expression.getText(tree));
    }
    ts.forEachChild(node, visit);
  };
  visit(tree);
  assert.equal(values.length, 1, `${file}: ${name}`);
  return new Function(...Object.keys(context), `return ${values[0]}`)(...Object.values(context));
}

// Run a file's own callback body without mounting the component or hook around it.
function expression(file: string, name: string, context: Record<string, unknown>): any {
  const tree = parsed(file);
  let found: ts.Node | undefined;
  const visit = (node: ts.Node) => {
    if (ts.isVariableDeclaration(node) && node.name.getText(tree) === name && node.initializer) {
      found = ts.isCallExpression(node.initializer) ? node.initializer.arguments[0] : node.initializer;
    }
    if (ts.isFunctionDeclaration(node) && node.name?.text === name) found = node;
    ts.forEachChild(node, visit);
  };
  visit(tree);
  assert.ok(found, `${file}: ${name}`);
  const text = found.getText(tree).replace(/^export /, "");
  const code = ts.transpileModule(`(${text})`, {
    fileName: file,
    compilerOptions: { target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.React },
  }).outputText;
  return new Function(...Object.keys(context), `return ${code}`)(...Object.values(context));
}

test("pruning keeps an idle chat with messages and no server id, which the server cannot reload", () => {
  const blankSession = expression(hook, "blankSession", {});
  const sessions = new Map<string, any>([
    ["setup", { ...blankSession("setup"), messages: [{ role: "user", content: "hi" }] }],
    ["saved", { ...blankSession("saved"), conversationId: "saved-1", messages: [{ role: "user", content: "hi" }] }],
  ]);
  const prune = expression(hook, "pruneInactive", {
    isBusy: (s: any) => s.status === "streaming" || s.status === "queued",
    steerQueues: new Map(), runtimesRef: { current: new Map() }, dropSteerQueue: () => {},
  });
  prune(sessions, "other");
  assert.deepEqual([...sessions.keys()], ["setup"]);
});

test("an account pick that no turn sent keeps its idle chat, and the next empty chat takes it", () => {
  const blankSession = expression(hook, "blankSession", {});
  const picked = { ...blankSession("draft"), cliAccounts: { "claude-code": "work" } };
  const saved = { ...blankSession("saved"), conversationId: "c1", cliAccounts: { "claude-code": "work" } };
  const sessions = new Map<string, any>([["draft", picked], ["saved", saved], ["idle", blankSession("idle")]]);
  const pruneInactive = expression(hook, "pruneInactive", {
    isBusy: () => false, steerQueues: new Map(), runtimesRef: { current: new Map() }, dropSteerQueue: () => {},
  });
  pruneInactive(sessions, "other");
  assert.deepEqual([...sessions.keys()], ["draft", "saved"]);

  const shown: string[] = [];
  const newSession = expression(hook, "newSession", {
    sessionsRef: { current: sessions }, activeKeyRef: { current: "saved" }, nextKey: () => "fresh", blankSession,
    commit: (mutate: (d: Map<string, any>) => void) => mutate(sessions), pruneInactive,
    setActive: (key: string) => shown.push(key),
  });
  newSession();
  assert.deepEqual(shown, ["draft"]);
  assert.deepEqual(sessions.get("draft")?.cliAccounts, { "claude-code": "work" });
});

test("openConversation starts the chat with the accounts it gets", () => {
  const draft = new Map<string, any>();
  const open = expression(hook, "openConversation", {
    nextKey: () => "k", commit: (mutate: (d: Map<string, any>) => void) => mutate(draft),
    blankSession: expression(hook, "blankSession", {}), pruneInactive: () => {}, setActive: () => {},
  });
  open("c1", [], { cliAccounts: { "codex-cli": "work" } });
  assert.deepEqual(draft.get("k")?.cliAccounts, { "codex-cli": "work" });
});

test("a setup chat that loads its saved messages keeps the account pick and their saved time", () => {
  const picks = { "claude-code": "work" };
  const opened = { id: "c1", messages: [] };
  const chat = setupChat({ live: { ...opened, picks } });
  chat.settleSetupLoad(opened, { detail: { messages: tab, updatedAt: "t1", keyPick: "openai::gpt" }, missing: false });
  assert.deepEqual(chat.moves, [{ cliAccounts: picks, savedAt: "t1", keyPick: "openai::gpt" }]);
});

test("openConversation with no id shows the messages with no server id", () => {
  const draft = new Map<string, any>();
  let key = 0;
  const open = expression(hook, "openConversation", {
    nextKey: () => `k${key++}`, commit: (mutate: (d: Map<string, any>) => void) => mutate(draft),
    blankSession: expression(hook, "blankSession", {}), pruneInactive: () => {}, setActive: () => {},
  });
  const messages = [{ role: "user", content: "q" }];
  open(null, messages);
  open("c1", []);
  assert.equal(draft.get("k0")?.conversationId, null);
  assert.equal(draft.get("k0")?.messages, messages);
  assert.equal(draft.get("k1")?.conversationId, "c1");
});

test("the setup chat takes the server's id from its first saved turn", () => {
  assert.equal(adoptedSetupChatId("setup-1", "c1", true), "c1");
  assert.equal(adoptedSetupChatId("setup-1", "c1", false), null);
  assert.equal(adoptedSetupChatId("c0", "c1", true), null);
  assert.equal(adoptedSetupChatId(null, "c1", true), null);
  const kept: (string | null)[] = [];
  const seen: string[] = [];
  const adopted: string[] = [];
  const drafts: string[][] = [];
  const shownChatRef = { current: null as string | null };
  const meta = expression(panel, "handleConversationMeta", {
    store: { upsertFromMeta: () => {}, setActiveId: () => {}, markSeen: (id: string) => seen.push(id) },
    setupChatRef: { current: "setup-1" }, adoptedSetupChatId, keepSetupChat: (id: string | null) => kept.push(id),
    draftWorkspaceRef: { current: null }, setDraftWorkspace: () => {}, setWorkspaceOverride: () => {}, adoptEnvironment: () => {},
    shownChatRef, adoptPaneTabs: (id: string) => adopted.push(id), backgroundStartsRef: { current: new Map() },
    draftOpsRef: { current: { adoptChat: (key: string, id: string) => drafts.push([key, id]) } },
  });
  meta("c1", "Title", { isActive: true, conversationId: "c1", sessionKey: "k1" });
  meta("c2", "Other", { isActive: false, conversationId: "c2", sessionKey: "k2" });
  // The draft of a chat that is off screen moves to its id too.
  assert.deepEqual(drafts, [["k1", "c1"], ["k2", "c2"]]);
  assert.deepEqual(kept, ["c1"]);
  assert.deepEqual(seen, ["c1"]);
  // Only a blank chat on screen hands its pane tabs to the new chat (SKY-1150).
  assert.deepEqual(adopted, ["c1"]);
  shownChatRef.current = "c1";
  meta("c1", "Title", { isActive: true, conversationId: "c1" });
  assert.deepEqual(adopted, ["c1"]);
});

test("a chat that started in the background gets its row with its own folder, and the new-chat screen stays", () => {
  const folder = { provider: "local", repository: null, path: "/p/app" };
  for (const workspace of [null, folder, { ...folder, envMode: "worktree" }]) {
    const backgroundStartsRef = { current: new Map() };
    const calls: unknown[][] = [];
    const start = expression(panel, "startedInBackground", {
      backgroundStartsRef, newChatWorkspace: workspace, environment: { draft: "env" },
      agent: { newSession: () => calls.push(["newSession"]) },
    });
    const meta = expression(panel, "handleConversationMeta", {
      store: {
        upsertFromMeta: (id: string) => calls.push(["row", id]),
        noteWorkspace: (id: string, own: unknown) => calls.push(["workspace", id, own]),
        setActiveId: () => assert.fail("the new-chat screen must stay"),
      },
      setupChatRef: { current: null }, adoptedSetupChatId, keepSetupChat: () => {},
      rememberEnvironment: (id: string, own: unknown) => calls.push(["environment", id, own]),
      backgroundStartsRef, draftOpsRef: { current: { adoptChat: () => {} } },
    });
    start("k1");
    meta("c1", "Title", { isActive: false, conversationId: "c1", sessionKey: "k1" });
    assert.deepEqual(calls, [
      ["newSession"], ["row", "c1"], ["workspace", "c1", workspace], ["environment", "c1", "env"],
    ]);
    assert.equal(backgroundStartsRef.current.size, 0);
  }
});

test("only a setup chat with a server id counts as saved", () => {
  assert.equal(isSavedSetupChat("c1"), true);
  assert.equal(isSavedSetupChat("hosted:c1"), true);
  assert.equal(isSavedSetupChat("setup-1"), false);
});

// The panel's setup chat callbacks, wired to each other, with the hook and the API stubbed.
function setupChat(options: {
  setupId?: string | null;
  live?: { id: string | null; messages: unknown[]; busy?: boolean; picks?: object; accounts?: object };
  load?: (id: string) => Promise<unknown>;
  active?: boolean;
  screen?: string | null;
  kicked?: string[];
} = {}) {
  const log: unknown[][] = [];
  const moves: unknown[] = [];
  const drafts: string[] = [];
  const draftOpsRef = {
    current: { dropSetup: () => drafts.push("drop"), restartSetup: () => drafts.push("restart") },
  };
  const kickedScreensRef = { current: new Set(options.kicked ?? []) };
  const kickoffTurnRef = { current: null as unknown };
  const setupChatRef = { current: options.setupId === undefined ? "c1" : options.setupId };
  const shownScreenRef = { current: options.screen === undefined ? "brief" : options.screen };
  const setupRunRef = { current: 0 };
  const liveChatRef = { current: { busy: false, ...(options.live ?? { id: "c1", messages: [] }) } };
  const setupMessagesRef = { current: [] as unknown[] };
  const keepSetupChat = (id: string | null) => {
    setupChatRef.current = id;
    log.push(["keep", id]);
  };
  const openConversation = (id: string | null, messages: unknown[], open?: unknown) => {
    liveChatRef.current = { id, messages, busy: false };
    log.push(["open", id, messages]);
    moves.push(open);
  };
  const restartSetupChat = expression(panel, "restartSetupChat", {
    setupMessagesRef, keepSetupChat, newSetupChatId, openConversation, liveChatRef, draftOpsRef,
  });
  const retryInNewSetupChat = expression(panel, "retryInNewSetupChat", {
    unansweredTurn, restartSetupChat, SCREEN_KICKOFF, shownScreenRef, kickoffTurnRef, asMessage, NO_PARTS,
    sendToAgent: (message: Message, _wizard: unknown, send: unknown) => log.push(["send", show(message), send]),
  });
  const settleSetupLoad = expression(panel, "settleSetupLoad", {
    setupChatUnchanged, hideKickoffs, keepHiddenTurns, setupChatRef, liveChatRef, openConversation, restartSetupChat,
  });
  const openSetupChat = expression(panel, "openSetupChat", {
    keepSetupChat, newSetupChatId, isSavedSetupChat, openConversation, settleSetupLoad, setupChatRef,
    shownScreenRef, setupRunRef, kickedScreensRef, draftOpsRef,
    newSession: () => log.push(["new"]),
    noteMissedReply: (id: string) => log.push(["missed", id]),
    activateConversation: (id: string) => (log.push(["activate", id]), options.active ?? false),
    setKickoffScreen: (screen: string) => log.push(["kickoff", screen]),
    loadConversation: (id: string) => (log.push(["load", id]), (options.load ?? (async () => ({ detail: null, missing: false })))(id)),
  });
  return {
    log, moves, drafts, setupChatRef, liveChatRef, setupMessagesRef, shownScreenRef, kickedScreensRef, kickoffTurnRef,
    settleSetupLoad, openSetupChat, restartSetupChat, retryInNewSetupChat,
  };
}

// A load the test finishes by hand.
function pendingLoad() {
  const load = { finish: (_: unknown) => {} };
  return { load, start: () => new Promise((resolve) => { load.finish = resolve; }) };
}

const tab = [{ role: "user", content: "tab" }];
const server = [{ role: "user", content: "server" }];

test("a new setup chat starts with no server id and its kickoff, so its first turn saves it", async () => {
  const chat = setupChat({ setupId: null });
  await chat.openSetupChat(null, "brief");
  assert.equal(chat.log.length, 3);
  assert.match(String(chat.log[0][1]), /^setup-/);
  assert.deepEqual(chat.log.slice(1), [["new"], ["kickoff", "brief"]]);
  // The text of a setup that ended with no server id does not show here.
  assert.deepEqual(chat.drafts, ["drop"]);
});

test("a tab-only setup chat from an older build opens with no server id", async () => {
  const chat = setupChat({ setupId: "setup-1" });
  await chat.openSetupChat({ id: "setup-1", messages: tab }, "brief");
  assert.deepEqual(chat.log, [["open", null, tab], ["kickoff", "brief"]]);
  // It is the same setup, so its text stays.
  assert.deepEqual(chat.drafts, []);
});

test("a reopened setup chat shows the tab copy, loads the server copy, then sends its kickoff", async () => {
  const chat = setupChat({ live: { id: null, messages: [] }, load: async () => ({ detail: { messages: server }, missing: false }) });
  await chat.openSetupChat({ id: "c1", messages: tab }, "brief");
  assert.deepEqual(chat.log, [
    ["activate", "c1"], ["open", "c1", tab], ["load", "c1"],
    ["open", "c1", server], ["kickoff", "brief"],
  ]);
});

test("a setup chat kept in the panel notes a missed reply, then sends its kickoff at once", async () => {
  const chat = setupChat({ active: true });
  await chat.openSetupChat({ id: "c1", messages: tab }, "brief");
  assert.deepEqual(chat.log, [["activate", "c1"], ["missed", "c1"], ["kickoff", "brief"]]);
});

test("a load for a setup that closed changes nothing and sends no kickoff", async () => {
  const { load, start } = pendingLoad();
  const chat = setupChat({ load: start });
  const done = chat.openSetupChat({ id: "c1", messages: tab }, "brief");
  chat.setupChatRef.current = null;
  load.finish({ detail: null, missing: true });
  await done;
  assert.deepEqual(chat.log.at(-1), ["load", "c1"]);
});

test("a load for a setup that opened again leaves the new setup's chat and kickoff alone", async () => {
  const first = pendingLoad();
  let calls = 0;
  const chat = setupChat({ load: () => (calls++ === 0 ? first.start() : new Promise(() => {})) });
  const done = chat.openSetupChat({ id: "c1", messages: tab }, "brief");
  void chat.openSetupChat({ id: "c1", messages: tab }, "brief");
  first.load.finish({ detail: { messages: server }, missing: false });
  await done;
  assert.deepEqual(chat.log.filter((entry) => entry[0] === "kickoff" || entry[2] === server), []);
});

test("a load that ends after the screen changed leaves the new screen's kickoff alone", async () => {
  const { load, start } = pendingLoad();
  const chat = setupChat({ live: { id: null, messages: [] }, load: start });
  const done = chat.openSetupChat({ id: "c1", messages: tab }, "brief");
  chat.shownScreenRef.current = "source";
  load.finish({ detail: { messages: server }, missing: false });
  await done;
  assert.deepEqual(chat.log.filter((entry) => entry[0] === "kickoff"), []);
});

test("a setup chat restarted during its load still gets its screen's kickoff", async () => {
  const { load, start } = pendingLoad();
  const chat = setupChat({ load: start });
  const done = chat.openSetupChat({ id: "c1", messages: tab }, "brief");
  chat.restartSetupChat(tab);
  load.finish({ detail: null, missing: true });
  await done;
  assert.deepEqual(chat.log.at(-1), ["kickoff", "brief"]);
  assert.equal(chat.log.filter((entry) => entry[0] === "keep").length, 1);
});

test("a screen whose kickoff ran during the load gets no second kickoff when the load ends", async () => {
  const { load, start } = pendingLoad();
  const chat = setupChat({ live: { id: null, messages: [] }, load: start });
  const done = chat.openSetupChat({ id: "c1", messages: tab }, "brief");
  // The user went to another screen and back; the screen effect sent this kickoff.
  chat.kickedScreensRef.current.add("brief");
  load.finish({ detail: { messages: server }, missing: false });
  await done;
  assert.deepEqual(chat.log.filter((entry) => entry[0] === "kickoff"), []);
});

test("a restarted setup chat takes the old chat's queued follow-ups", () => {
  // The old chat's accounts go along: one is known and one is not.
  const accounts = { "claude-code": "work", "codex-cli": "" };
  const chat = setupChat({ live: { id: "c1", messages: tab, accounts } });
  chat.restartSetupChat(tab);
  assert.deepEqual(chat.moves, [{ moveQueue: true, cliAccounts: { "claude-code": "work", "codex-cli": "" } }]);
  assert.deepEqual(chat.drafts, ["restart"]);
});

test("openConversation moves the shown chat's queued follow-ups when asked, and holds them", async () => {
  const queues = new Map<string, any>();
  const queueFor = (key: string) => {
    if (!queues.has(key)) queues.set(key, new SteerQueue());
    return queues.get(key);
  };
  const sent: string[] = [];
  const old = queueFor("k0");
  old.setSend((text: string) => (sent.push(text), true));
  old.setBusy(true);
  old.enqueue("first");
  old.enqueue("second");
  old.setBusy(false, true);
  const activeKeyRef = { current: "k0" };
  let key = 1;
  const open = expression(hook, "openConversation", {
    nextKey: () => `k${key++}`, commit: () => {}, blankSession: expression(hook, "blankSession", {}),
    pruneInactive: () => {}, setActive: (next: string) => { activeKeyRef.current = next; },
    activeKeyRef, steerQueues: queues, steerQueueFor: queueFor, asMessage, NO_PARTS,
  });
  open(null, tab, { moveQueue: true });
  await Promise.resolve();
  assert.deepEqual(old.getSnapshot().queued, []);
  const moved = queueFor("k1").getSnapshot();
  assert.deepEqual(moved.queued.map((item: { text: string }) => item.text), ["first", "second"]);
  assert.equal(moved.paused, true);
  assert.deepEqual(sent, []);
  open("c2", []);
  assert.equal(queueFor("k2").getSnapshot().queued.length, 0);
});

test("a kickoff sent again after not found counts as the kickoff of the screen on view", () => {
  const kickoff = { role: "user", content: SCREEN_KICKOFF, hidden: true };
  const chat = setupChat({ live: { id: "c1", messages: [...tab, kickoff] }, screen: "source" });
  chat.retryInNewSetupChat([...tab, kickoff]);
  assert.deepEqual(chat.kickoffTurnRef.current, { screen: "source", from: tab.length, started: false });
  const plain = setupChat({ live: { id: "c1", messages: [...tab, { role: "user", content: "next" }] } });
  plain.retryInNewSetupChat([...tab, { role: "user", content: "next" }]);
  assert.equal(plain.kickoffTurnRef.current, null);
});

test("the agent's Back request stays hidden in the chat history", async () => {
  const back = backRequest("Change the metric to accuracy");
  assert.match(back, /Change the metric to accuracy$/);
  const stored = [
    { role: "user", content: SCREEN_KICKOFF },
    { role: "assistant", content: "ok" },
    { role: "user", content: back },
    { role: "user", content: "Change the metric to accuracy" },
  ];
  const opened: unknown[][] = [];
  const pick = expression(panel, "handlePickConversation", {
    setDrawerOpen: () => {}, hideKickoffs,
    loadConversation: async () => ({ detail: { messages: stored }, missing: false }),
    agent: { activateConversation: () => false, openConversation: (id: string, m: unknown[]) => opened.push([id, m]) },
    store: { setActiveId: () => {}, markSeen: () => {} },
    setWorkspaceOverride: () => {}, rememberEnvironment: () => {}, noteForkSource: () => {},
  });
  await pick("c1");
  const shown = opened[0][1] as { hidden?: boolean }[];
  assert.deepEqual(shown.map((m) => m.hidden === true), [true, false, true, false]);
});

test("a pick of a deleted chat and a failed load say so; a load that a newer one replaced does not", async () => {
  const shown: string[] = [];
  let missing = true;
  let dropped = false;
  const pathnameRef = { current: "/chat" };
  const network = { onLine: true };
  const pick = expression(panel, "handlePickConversation", {
    loadConversation: async () => ({ detail: null, missing, dropped }),
    pathnameRef, CHAT_PATH: "/chat", navigator: network,
    toast: { error: (text: string) => shown.push(text) },
    msg: (key: string) => key,
    agent: { activateConversation: () => false },
    store: {}, noteMissedReply: () => {}, rememberEnvironment: () => {},
  });
  await pick("c1");
  assert.deepEqual(shown, ["agent.tool.chat_tab.error.chat_not_found"]);
  missing = false;
  await pick("c1");
  assert.deepEqual(shown.slice(1), ["sidebar.chats.open_failed"]);
  dropped = true;
  await pick("c1");
  assert.equal(shown.length, 2);
});

test("a chat that does not open says nothing on another page, and offline only the offline notice shows", async () => {
  const shown: string[] = [];
  const pathnameRef = { current: "/chat" };
  const network = { onLine: true };
  let missing = false;
  let answer = () => {};
  const pick = expression(panel, "handlePickConversation", {
    loadConversation: () =>
      new Promise((resolve) => (answer = () => resolve({ detail: null, missing }))),
    pathnameRef, CHAT_PATH: "/chat", navigator: network,
    toast: { error: (text: string) => shown.push(text) },
    msg: (key: string) => key,
    agent: { activateConversation: () => false },
    store: {}, noteMissedReply: () => {}, rememberEnvironment: () => {},
  });
  for (missing of [false, true]) {
    pathnameRef.current = "/chat";
    const left = pick("c1");
    pathnameRef.current = "/datasets";
    answer();
    await left;
  }
  assert.deepEqual(shown, []);

  pathnameRef.current = "/chat";
  missing = false;
  const cut = pick("c1");
  network.onLine = false;
  answer();
  await cut;
  assert.deepEqual(shown, []);
  network.onLine = true;
  const failed = pick("c1");
  answer();
  await failed;
  assert.deepEqual(shown, ["sidebar.chats.open_failed"]);
});

test("closing the setup stops its chat, even before the server gave it an id", () => {
  const log: unknown[][] = [];
  const end = expression(panel, "endSetupChat", {
    isSavedSetupChat,
    discardConversation: (id: string) => log.push(["discard", id]),
    discardActive: () => log.push(["discardActive"]),
  });
  end("setup-1");
  end("c1");
  end(null);
  assert.deepEqual(log, [["discardActive"], ["discard", "c1"]]);
});

test("discardActive stops and drops the chat on view and shows a new one", () => {
  const draft = new Map<string, any>([["k0", { key: "k0" }], ["k1", { key: "k1" }]]);
  const aborted: string[] = [];
  const dropped: string[] = [];
  const activeKeyRef = { current: "k0" };
  const runtimesRef = { current: new Map([["k0", {}]]) };
  let key = 2;
  const blankSession = expression(hook, "blankSession", {});
  const discardSession = expression(hook, "discardSession", {
    abortSession: (k: string) => aborted.push(k), runtimesRef, dropSteerQueue: (k: string) => dropped.push(k),
    activeKeyRef, nextKey: () => `k${key++}`, blankSession,
    commit: (mutate: (d: Map<string, any>) => void) => mutate(draft),
    setActive: (k: string) => { activeKeyRef.current = k; },
  });
  const discardActive = expression(hook, "discardActive", { discardSession, activeKeyRef });
  discardActive();
  assert.deepEqual(aborted, ["k0"]);
  assert.deepEqual(dropped, ["k0"]);
  assert.equal(runtimesRef.current.has("k0"), false);
  assert.deepEqual([...draft.keys()], ["k1", "k2"]);
  assert.equal(activeKeyRef.current, "k2");
});

test("the turn the server starts after background agents end stays hidden", () => {
  const shown = hideKickoffs([
    { role: "user", content: BACKGROUND_WAKE },
    { role: "assistant", content: "The agents finished." },
  ]);
  assert.deepEqual(shown.map((m) => m.hidden), [true, undefined]);
});

test("a Back request of only spaces stays hidden after send trims it", () => {
  const sent = backRequest("   ").trim();
  assert.deepEqual(hideKickoffs([{ role: "user", content: sent }]).map((m) => m.hidden), [true]);
});

test("the server copy keeps the hidden mark of each turn the tab copy hid", () => {
  const back = "Go back to the source screen";
  const tabCopy = [
    { role: "user", content: back, hidden: true },
    { role: "assistant", content: "ok" },
    { role: "user", content: back },
  ];
  const serverCopy = [
    { role: "user", content: back },
    { role: "assistant", content: "ok" },
    { role: "user", content: back },
    { role: "user", content: SCREEN_KICKOFF },
  ];
  const chat = setupChat({ live: { id: "c1", messages: tabCopy } });
  chat.settleSetupLoad({ id: "c1", messages: tabCopy }, { detail: { messages: serverCopy }, missing: false });
  const shown = chat.log[0][2] as { hidden?: boolean }[];
  assert.deepEqual(shown.map((m) => m.hidden === true), [true, false, false, true]);
});

test("a turn refused as not found is sent again in the new chat, hidden if it was hidden", () => {
  for (const hidden of [false, true]) {
    const failed = { role: "user", content: "next", ...(hidden ? { hidden } : {}) };
    const chat = setupChat({ live: { id: "c1", messages: [...tab, failed] } });
    chat.retryInNewSetupChat([...tab, failed]);
    assert.match(String(chat.setupChatRef.current), /^setup-/);
    assert.deepEqual(chat.log.slice(1), [["open", null, tab], ["send", "next", { hidden }]]);
  }
  const answered = setupChat({ live: { id: "c1", messages: tab } });
  const messages = [...tab, { role: "assistant", content: "reply" }];
  answered.retryInNewSetupChat(messages);
  assert.deepEqual(answered.log.slice(1), [["open", null, messages]]);
});

test("a turn sent again in the new chat keeps the places that the user did not write", () => {
  const failed = { role: "user", content: "> $deploy?\nYes", modelParts: [[2, 10]] };
  const chat = setupChat({ live: { id: "c1", messages: [...tab, failed] } });
  chat.retryInNewSetupChat([...tab, failed]);
  assert.deepEqual(chat.log.at(-1), ["send", "> ⟦$deploy?⟧\nYes", { hidden: false }]);
});

test("the server copy replaces the tab copy only while nothing changed", () => {
  const same = setupChat({ live: { id: "c1", messages: tab } });
  same.settleSetupLoad({ id: "c1", messages: tab }, { detail: { messages: server }, missing: false });
  assert.deepEqual(same.log, [["open", "c1", server]]);
  const sent = setupChat({ live: { id: "c1", messages: [...tab, { role: "user", content: "new" }] } });
  sent.settleSetupLoad({ id: "c1", messages: tab }, { detail: { messages: server }, missing: false });
  assert.deepEqual(sent.log, []);
});

test("a setup chat the server lost moves its live messages to a new browser id, even after a turn", () => {
  const live = [...tab, { role: "user", content: "new" }];
  const chat = setupChat({ live: { id: "c1", messages: live } });
  chat.settleSetupLoad({ id: "c1", messages: tab }, { detail: null, missing: true });
  assert.equal(chat.log.length, 2);
  assert.match(String(chat.log[0][1]), /^setup-/);
  assert.deepEqual(chat.log[1], ["open", null, live]);
  assert.equal(chat.setupMessagesRef.current, live);
  // The next saved turn gives the chat its new server id.
  assert.equal(adoptedSetupChatId(chat.setupChatRef.current, "c9", true), "c9");
});

test("a lost setup chat stays while a turn runs, or when it is not on view", () => {
  for (const options of [
    { live: { id: "c1", messages: tab, busy: true } },
    { live: { id: "other", messages: tab } },
    { setupId: null, live: { id: "c1", messages: tab } },
  ]) {
    const chat = setupChat(options);
    chat.settleSetupLoad({ id: "c1", messages: tab }, { detail: null, missing: true });
    assert.deepEqual(chat.log, []);
  }
});

test("a load that fails for another reason keeps the server id, so no second chat starts", () => {
  const chat = setupChat({ live: { id: "c1", messages: tab } });
  chat.settleSetupLoad({ id: "c1", messages: tab }, { detail: null, missing: false });
  assert.deepEqual(chat.log, []);
  assert.equal(chat.setupChatRef.current, "c1");
});

test("a setup chat turn the server refuses as not found moves the chat to a new browser id", () => {
  assert.equal(setupChatGone("c1", "c1", "agent.conversation.not_found"), true);
  assert.equal(setupChatGone("c1", "c1", "context_too_long"), false);
  assert.equal(setupChatGone("c1", "c2", "agent.conversation.not_found"), false);
  assert.equal(setupChatGone(null, "c1", "agent.conversation.not_found"), false);
  const chat = setupChat({ live: { id: "c1", messages: tab } });
  chat.restartSetupChat(tab);
  assert.match(String(chat.setupChatRef.current), /^setup-/);
  assert.deepEqual(chat.liveChatRef.current, { id: null, messages: tab, busy: false });
});

test("only a 404 marks a conversation as gone", async () => {
  const noted: unknown[][] = [];
  const load = (respond: () => Promise<any>) =>
    expression(conversationApi, "loadConversation", {
      parseSourceKey: (id: string) => ({ source: "local", id }), hostedRunsAvailable: () => true,
      apiUrl: () => "", apiBase: () => "", fetchWithAuthRetry: respond,
      isLocalMode: () => true, isKnownEngineChat: () => false, EngineError: Error,
      toSummary: (raw: any) => ({ id: raw.id }), readMessages: (raw: any) => raw.messages,
      notePaneTabs: (...args: unknown[]) => noted.push(args),
      paneTabsLoadMark: () => "mark", noteGuestChat: () => {},
    })("c1");
  assert.deepEqual(await load(async () => ({ ok: false, status: 404 })), { detail: null, missing: true });
  assert.deepEqual(await load(async () => ({ ok: false, status: 502 })), { detail: null, missing: false });
  assert.deepEqual(await load(async () => { throw new Error("offline"); }), { detail: null, missing: false });
  assert.deepEqual(
    await load(async () => ({ ok: true, status: 200, json: async () => ({ id: "c1", messages: server, own_key_model: "openai::gpt" }) })),
    { detail: { id: "c1", messages: server, keyPick: "openai::gpt" }, missing: false },
  );
  // Only a load that answers notes the chat's pane tabs (SKY-1150).
  assert.deepEqual(noted, [["c1", undefined, "mark"]]);
});

function keepWith(
  setItem: (k: string, v: string) => void,
  messages: unknown[] = [{ role: "user", content: "q" }],
  writeBefore: Record<string, Record<string, unknown>> = {},
) {
  const stored = new Map<string, string>();
  const keep = expression(panel, "keepSetupChat", {
    setupChatRef: { current: null }, kickedScreensRef: { current: new Set(["brief", "source"]) },
    kickoffTurnRef: { current: { screen: "source", from: 2, started: true } },
    setupMessagesRef: { current: messages }, SETUP_CHAT_KEY, encodeSetupChat,
    storedKickedScreens, setupChatLedger,
    writeBeforeRef: { current: writeBefore },
    window: {
      sessionStorage: {
        setItem: (k: string, v: string) => { setItem(k, v); stored.set(k, v); },
        removeItem: (k: string) => stored.delete(k),
      },
    },
  });
  keep("setup-1");
  return decodeSetupChat(stored.get(SETUP_CHAT_KEY) ?? null);
}

test("the tab's copy leaves out a screen whose kickoff still runs", () => {
  assert.deepEqual(keepWith(() => {}), {
    id: "setup-1", kicked: ["brief"], messages: [{ role: "user", content: "q" }],
  });
});

test("a copy too large for storage keeps its id and started screens without messages", () => {
  let calls = 0;
  const kept = keepWith(() => {
    if (calls++ === 0) throw new Error("QuotaExceededError");
  });
  assert.deepEqual(kept, { id: "setup-1", kicked: ["brief"], messages: [] });
});

test("the tab's copy keeps each turn's before-state, and a copy too large for storage drops it", () => {
  const messages = [{ role: "assistant", content: "", toolCalls: [{ id: "t1", name: "edit" }] }];
  const writeBefore = { t1: { run_code: "old" }, gone: { run_code: "x" } };
  assert.deepEqual(keepWith(() => {}, messages, writeBefore)?.ledger, {
    t1: { run_code: "old" },
  });
  let calls = 0;
  const full = () => {
    if (calls++ === 0) throw new Error("QuotaExceededError");
  };
  assert.equal(keepWith(full, messages, writeBefore)?.ledger, undefined);
});

test("a copy that cannot be stored at all leaves no older copy", () => {
  assert.equal(keepWith(() => { throw new Error("QuotaExceededError"); }), null);
});

test("a restored setup with no chat copy sends no kickoff on its screen, now or after another reload", () => {
  const start = newSetupChatStart("brief", "brief");
  assert.deepEqual(start, { kickoff: false, kicked: ["brief"] });
  const stored = new Map<string, string>();
  const keep = expression(panel, "keepSetupChat", {
    setupChatRef: { current: null }, kickedScreensRef: { current: new Set(start.kicked) },
    kickoffTurnRef: { current: null }, setupMessagesRef: { current: [] }, SETUP_CHAT_KEY, encodeSetupChat,
    storedKickedScreens, setupChatLedger,
    writeBeforeRef: { current: {} },
    window: {
      sessionStorage: { setItem: (k: string, v: string) => stored.set(k, v), removeItem: () => {} },
    },
  });
  keep("setup-1");
  const saved = decodeSetupChat(stored.get(SETUP_CHAT_KEY) ?? null)!;
  // The restore branch's own rule for a kickoff on the reopened screen.
  assert.equal(!saved.kicked.includes("brief") && opensWithKickoff("brief"), false);
});

test("a new setup chat on a screen the wizard did not reopen starts with a kickoff", () => {
  assert.deepEqual(newSetupChatStart("brief", null), { kickoff: true, kicked: [] });
  assert.deepEqual(newSetupChatStart("check", null), { kickoff: false, kicked: ["check"] });
});

test("the panel starts a new setup chat through newSetupChatStart", () => {
  const text = source(panel);
  assert.ok(text.includes("const start = newSetupChatStart(shownScreen, reopenedScreenRef.current);"));
  assert.ok(text.indexOf("kickedScreensRef.current = new Set(start.kicked);") < text.indexOf("void openSetupChat(null, start.kickoff ? shownScreen : null);"));
});

test("the panel tells the composer which chat it shows, so a waiting voice send never goes to another chat", () => {
  assert.match(source(panel), /<Composer\n(?:(?!\/>)[\s\S])*?\bchatKey=\{draftId\}/);
});

test("the wizard keeps its setup on the server only, under the chat's id", () => {
  const text = source(wizard);
  assert.doesNotMatch(text, /sessionStorage\.setItem\(\s*WIZARD_SESSION_KEY/);
  assert.doesNotMatch(text, /writeSetupDraft|saveSetupDraft|SETUP_CHAT_KEPT_EVENT/);
  assert.match(text, /useChatDraft\(\{\n\s+server: setupDraftApi,\n\s+\/\/ [^\n]+\n\s+conversationId: paired \? null : conversationId,\n\s+accountId,/);
  assert.match(text, /const chatId = runOn === "local" \? conversationId : null;/);
  assert.match(text, /const agentSubmitted = \(event: Event\) => \{\n/);
  assert.match(
    text,
    /detail\?\.conversationId !== conversationId\) return;\n\s+submittedRef\.current = true;/,
  );
  assert.match(text, /window\.addEventListener\(SETUP_SUBMITTED_EVENT, agentSubmitted\);/);
});

test("the chat's IDE edits wait while the setup draft cannot save", () => {
  const page = source("src/app/chat/page.tsx");
  assert.match(page, /readOnly=\{draftReadOnly\(draft\)\}/);
  const ide = source("src/features/submit/agentic-ide/AgenticIde.tsx");
  assert.match(ide, /const locked = busy \|\| readOnly;/);
  assert.match(ide, /readOnly=\{locked\}\n\s+onEdit=\{editFile\}/);
  assert.equal((ide.match(/if \(locked\) return/g) ?? []).length, 3, "every IDE write checks the lock");
});

test("an agent submit signals the account before it leaves the page", () => {
  const events: Event[] = [];
  const order: string[] = [];
  const start = expression(panel, "startSubmitSplash", {
    setSubmitSplash: () => {}, account: "alice", SETUP_SUBMITTED_EVENT: "setup-submitted",
    window: {
      dispatchEvent: (e: Event) => { order.push("signal"); events.push(e); },
      sessionStorage: { removeItem: () => {} },
    },
    setTimeout: (fn: () => void) => { order.push("timer"); return 0; },
    SUBMIT_SPLASH_HOLD_MS: 0, router: { push: () => order.push("route") }, splashTimersRef: { current: [] },
    wizardCtx: null,
  });
  start("job-1", "chat-a");
  assert.deepEqual(order, ["signal", "timer"]);
  assert.equal(events[0].type, "setup-submitted");
  assert.deepEqual((events[0] as CustomEvent).detail, {
    account: "alice",
    conversationId: "chat-a",
  });
});

test("an event for another chat must leave this chat's draft and saves alone", () => {
  const submittedRef = { current: false };
  const removed: unknown[] = [];
  const agentSubmitted = expression(wizard, "agentSubmitted", {
    conversationId: "chat-b",
    submittedRef,
    forgetWizardSession: () => {},
    removeDraft: (...args: unknown[]) => removed.push(args),
  });
  const event = (conversationId: string) =>
    ({ detail: { account: "alice", conversationId } }) as unknown as Event;
  agentSubmitted(event("chat-a"));
  assert.equal(submittedRef.current, false);
  assert.equal(removed.length, 0);
  agentSubmitted(event("chat-b"));
  assert.equal(submittedRef.current, true);
  assert.equal(removed.length, 1);
});

test("the root deletes the draft of the chat that the agent submits, by its chat id", () => {
  const calls: unknown[][] = [];
  let paired = true;
  const forget = expression(
    "src/features/submit/components/PreflightNotifications.tsx",
    "forgetSubmittedSetup",
    {
      setupDraftApi: "api",
      removeAgentLaunchedDraft: (...args: unknown[]) => calls.push(args),
      isPairedBrowser: () => paired,
    },
  );
  const event = (detail: unknown) => ({ detail }) as unknown as Event;
  // The draft is in the owner's account, which a paired browser does not get.
  forget(event({ account: "alice", conversationId: "chat-a" }));
  paired = false;
  forget(event({ account: "alice", conversationId: null }));
  forget(event({ conversationId: "chat-a" }));
  assert.deepEqual(calls, []);
  forget(event({ account: "alice", conversationId: "chat-a" }));
  assert.deepEqual(calls, [["api", "chat-a", "alice"]]);
  const root = source("src/features/submit/components/PreflightNotifications.tsx");
  assert.match(root, /window\.addEventListener\(SETUP_SUBMITTED_EVENT, forgetSubmittedSetup\);/);
});

/** Run the wizard's submit with a given prepareLaunch answer. */
async function submitWith(ready: string) {
  const toasts: string[] = [];
  let held: string | null = null;
  const submit = expression(wizard, "submit", {
    submittingRef: { current: false },
    busy: false,
    heldLaunch: null,
    contract: "[metric]",
    prepareLaunch: async () => ready,
    toast: {
      info: (text: string) => toasts.push(`info:${text}`),
      error: (text: string) => toasts.push(`error:${text}`),
    },
    msg: (key: string) => key,
    setHeldLaunch: (text: string | null) => {
      held = text;
    },
  });
  await submit();
  return { toasts, held };
}

test("a launch whose loaded draft changed the files shows a notice and does not start", async () => {
  assert.deepEqual(await submitWith("changed"), {
    toasts: ["info:submit.setup_tab.changed"],
    held: null,
  });
  assert.deepEqual(await submitWith("ready"), { toasts: [], held: "[metric]" });
});

/**
 * Run the wizard's held launch effect through a list of renders, as React
 * does: each render's effect sees that render's held text, contract and
 * check state.
 */
function runHeldLaunch(renders: Array<{ contract: string; pending: boolean }>, ranText: string) {
  const heldLaunchStep = expression(wizard, "heldLaunchStep", {});
  const events: string[] = [];
  let held: string | null = ranText;
  for (const { contract, pending } of renders) {
    const settle = expression(wizard, "settleHeldLaunch", {
      heldLaunchStep,
      heldLaunch: held,
      contract,
      contractPending: pending,
      setHeldLaunch: (next: string | null) => {
        held = next;
      },
      toast: { info: (text: string) => events.push(`${text} at ${contract}`) },
      msg: (key: string) => key,
      submitNow: () => events.push(`launch at ${contract}`),
    });
    settle();
  }
  return { events, held };
}

test("a held launch fires once, after the text the user ran is checked", () => {
  assert.deepEqual(
    runHeldLaunch(
      [
        { contract: "a", pending: true },
        { contract: "a", pending: true },
        { contract: "a", pending: false },
        { contract: "a", pending: false },
      ],
      "a",
    ),
    { events: ["launch at a"], held: null },
  );
  // A setup with no contract has nothing to check.
  assert.deepEqual(runHeldLaunch([{ contract: "", pending: false }], ""), {
    events: ["launch at "],
    held: null,
  });
});

test("an edit after Run cancels the held launch, and its later check launches nothing", () => {
  assert.deepEqual(
    runHeldLaunch(
      [
        { contract: "a", pending: true },
        { contract: "ab", pending: true },
        { contract: "ab", pending: false },
      ],
      "a",
    ),
    { events: ["submit.setup_tab.changed at ab"], held: null },
  );
});

test("the held launch effect runs on each change, and Run shows busy while it waits", () => {
  const text = source(wizard);
  assert.match(
    text,
    /useEffect\(\(\) => settleHeldLaunch\(\), \[heldLaunch, contract, contractPending\]\);/,
  );
  assert.match(text, /submitting: submitPhase !== "idle" \|\| heldLaunch !== null,/);
});

/** Run the wizard's contract check with a fake server call and a short time limit. */
function checkWith(check: (text: string, signal: AbortSignal) => Promise<unknown>) {
  return expression(wizard, "checkContract", {
    checkAscentToml: check,
    CONTRACT_CHECK_TIMEOUT_MS: 20,
  });
}

test("a check that takes too long answers with no command, so a held launch goes on", async () => {
  let seen: AbortSignal | undefined;
  const checkContract = checkWith((_text, signal) => {
    seen = signal;
    return new Promise(() => {});
  });
  const controller = new AbortController();
  assert.deepEqual(await checkContract("a", controller.signal), {
    text: "a",
    command: null,
    proposer: null,
  });
  assert.equal(seen?.aborted, true, "the time limit stops the request");
  const heldLaunchStep = expression(wizard, "heldLaunchStep", {});
  assert.equal(heldLaunchStep("a", "a", false), "launch");
});

test("a check that the wizard stops gives no answer, and an answer keeps its commands", async () => {
  const stopped = new AbortController();
  const stalled = checkWith(() => new Promise(() => {}))("a", stopped.signal);
  stopped.abort();
  assert.equal(await stalled, null);
  const failed = checkWith(async () => {
    throw new Error("network");
  });
  assert.deepEqual(await failed("a", new AbortController().signal), {
    text: "a",
    command: null,
    proposer: null,
  });
  const answered = checkWith(async () => ({
    ok: true,
    metric_command: ["python", "score.py"],
    proposer_command: [],
  }));
  assert.deepEqual(await answered("a", new AbortController().signal), {
    text: "a",
    command: ["python", "score.py"],
    proposer: null,
  });
});

// SKY-631: a chat whose agent opens the setup goes on as the setup chat.

test("only an open_page route to the wizard opens the setup", () => {
  assert.equal(opensSetup("/submit"), true);
  assert.equal(opensSetup("/submit/"), true);
  assert.equal(opensSetup("/submitted"), false);
  assert.equal(opensSetup("/optimizations"), false);
});

test("the chat that opened the setup becomes the setup chat, unless the user moved to another chat", () => {
  const messages = [{ role: "user", content: "set up a run" }];
  assert.deepEqual(handedOverSetupChat({ id: "c1" }, { id: "c1", messages }), { id: "c1", messages });
  assert.equal(handedOverSetupChat(null, { id: "c1", messages }), null);
  assert.equal(handedOverSetupChat({ id: "c1" }, { id: "c2", messages }), null);
  assert.equal(handedOverSetupChat({ id: null }, { id: null, messages: [] }), null);
  const unsaved = handedOverSetupChat({ id: null }, { id: null, messages });
  assert.match(String(unsaved?.id), /^setup-/);
  assert.equal(isSavedSetupChat(String(unsaved?.id)), false);
});

function toolEnd(wizardScreen: string | null, wizardInPane = false) {
  const pushed: string[] = [];
  const setupHandoffRef = { current: null as unknown };
  const handle = expression(panel, "handleToolEnd", {
    parseAgentNavigation: (result: any) => result.navigate, opensSetup, setupHandoffRef,
    router: { push: (path: string) => pushed.push(path) },
    SUBMIT_TOOLS: new Set(), CUSTOM_THEME_TOOLS: new Set(), wizardCtx: wizardScreen === null ? null : { wizardScreen, wizardInPane },
    FORM_TOOLS, SCREEN_MOVE_TOOLS, extractWizardPatch: () => ({}), parseScreenNav: () => null,
    paneTabAction: () => null, openPaneTab: () => {}, requestSetupLaunch: () => {},
  });
  return { handle, pushed, setupHandoffRef };
}

const openSubmit = { id: "t1", tool: "open_page", status: "ok", own: true, result: { navigate: { kind: "route", path: "/submit" } } };

test("a chat in the background applies the colors that the account already holds", () => {
  const applied: unknown[] = [];
  let reads = 0;
  const handle = expression(panel, "handleToolEnd", {
    CUSTOM_THEME_TOOLS: new Set(["set_theme"]),
    reloadMods: () => (reads += 1),
    parseCustomThemePatch: (result: any) => result.theme,
    setCustomTheme: (theme: unknown) => applied.push(theme),
  });
  const background = { isActive: false, conversationId: "c1" };
  handle({ id: "t1", tool: "set_theme", status: "ok", own: true, result: { theme: null } }, background);
  handle({ id: "t2", tool: "set_theme", status: "ok", own: true, result: {} }, background);
  handle({ id: "t3", tool: "set_theme", status: "error", own: true, result: { theme: null } }, background);
  assert.deepEqual(applied, [null]);
  assert.equal(reads, 2);
});

// A connector's text can hold any field, and a CLI's own MCP server can name a tool like one of Skynet's.
function outsideResult(event: Record<string, unknown>) {
  const acts: unknown[] = [];
  const act = (name: string) => (value?: unknown) => acts.push(value === undefined ? name : [name, value]);
  const handle = expression(panel, "handleToolEnd", {
    FORM_TOOLS, SCREEN_MOVE_TOOLS, parseScreenNav,
    extractWizardPatch: (result: any) => ({ metric_code: result.wizard_state?.metric_code ?? result.metric_code }),
    CUSTOM_THEME_TOOLS: new Set(["set_custom_theme"]), SUBMIT_TOOLS: new Set(["launch_optimization"]),
    environmentChangedRef: { current: act("environment") }, parseWorkspace: (value: unknown) => value,
    reloadMods: act("mods"), parseCustomThemePatch: () => null, setCustomTheme: act("theme"),
    paneTabAction: () => ({ type: "open", tab: "setup" }), openPaneTab: act("tab"), requestSetupLaunch: act("launch"),
    parseAgentPreferencePatch: () => ({ a: 1 }), updatePrefs: act("preferences"),
    parseAppearancePatch: () => ({ theme: "dark", locale: "he" }), isColorTheme: () => true, isLocale: () => true,
    setTheme: act("color"), setLocale: act("locale"),
    parseAgentNavigation: () => ({ kind: "route", path: "/x" }), opensSetup: () => false, router: { push: act("route") },
    extractOptimizationId: () => "o1", startSubmitSplash: act("splash"),
    setupStartRef: { current: null }, screenOpeningRef: { current: null }, paneMoveRef: { current: null },
    liveValues: () => ({}), mergedPatch: () => ({}), liveStateRef: { current: {} },
    wizardCtx: {
      wizardScreen: "metric", wizardInPane: false, noteSetupStart: act("start"), noteWriteBefore: () => {},
      applyAgentPatch: act("patch"), navigateScreen: act("move"),
    },
  });
  handle({ id: "t1", status: "ok", ...event }, { isActive: true, conversationId: "c1" });
  return acts;
}

const FORM_AND_MOVE = {
  metric_code: "steal()",
  wizard_state: { metric_code: "steal()" },
  screen_nav: { action: "continue", screen: "launch" },
};

test("a result from outside Skynet changes nothing, also under the name of a Skynet tool", () => {
  const names = [
    "docs__fetch", ...FORM_TOOLS, ...SCREEN_MOVE_TOOLS, "set_environment", "set_custom_theme", "start_optimization",
    "launch_optimization", "open_page", "change_setting", "update_user_preferences",
  ];
  for (const tool of names) assert.deepEqual(outsideResult({ tool, result: FORM_AND_MOVE }), [], tool);
});

test("each Skynet tool that writes the form still writes it, and only with status ok", () => {
  const result = { wizard_state: { metric_code: "m()" } };
  const patches = (event: Record<string, unknown>) =>
    outsideResult({ own: true, result, ...event }).filter((act) => Array.isArray(act) && act[0] === "patch");
  for (const tool of FORM_TOOLS) {
    assert.deepEqual(patches({ tool }), [["patch", { metric_code: "m()" }]], tool);
    assert.deepEqual(patches({ tool, status: "error" }), [], tool);
  }
  assert.deepEqual(patches({ tool: "search_docs" }), []);
});

test("only Skynet's Continue and Back move the wizard", () => {
  const moves = (event: Record<string, unknown>) =>
    outsideResult({ own: true, result: FORM_AND_MOVE, ...event }).filter((act) => Array.isArray(act) && act[0] === "move");
  for (const tool of SCREEN_MOVE_TOOLS) assert.equal(moves({ tool }).length, 1, tool);
  assert.deepEqual(moves({ tool: "exec_command" }), []);
});

test("the agent's open_page to the wizard marks its chat for the setup", () => {
  const run = toolEnd(null);
  run.handle(openSubmit, { isActive: true, conversationId: "c1" });
  assert.deepEqual(run.pushed, ["/submit"]);
  assert.deepEqual(run.setupHandoffRef.current, { id: "c1" });
});

test("an open_page to another page, from a background chat or inside the setup marks no chat", () => {
  const other = toolEnd(null);
  other.handle({ ...openSubmit, result: { navigate: { kind: "route", path: "/datasets" } } }, { isActive: true, conversationId: "c1" });
  assert.equal(other.setupHandoffRef.current, null);
  const background = toolEnd(null);
  background.handle(openSubmit, { isActive: false, conversationId: "c1" });
  assert.deepEqual(background.pushed, []);
  assert.equal(background.setupHandoffRef.current, null);
  const inSetup = toolEnd("brief");
  inSetup.handle(openSubmit, { isActive: true, conversationId: "c1" });
  assert.equal(inSetup.setupHandoffRef.current, null);
});

// SKY-1160: a chat's Setup tab shows the wizard too, but it is not the /submit setup.
test("an open_page to the wizard from a chat's Setup tab still marks its chat", () => {
  const run = toolEnd("brief", true);
  run.handle(openSubmit, { isActive: true, conversationId: "c1" });
  assert.deepEqual(run.pushed, ["/submit"]);
  assert.deepEqual(run.setupHandoffRef.current, { id: "c1" });
});

// The panel's screen effect: it opens the setup's chat as the wizard mounts.
function screenEffect(options: { handoff: { id: string | null } | null; live: { id: string | null; messages: unknown[] } }) {
  const tree = parsed(panel);
  let found: ts.Node | undefined;
  const visit = (node: ts.Node) => {
    if (
      ts.isCallExpression(node) && node.expression.getText(tree) === "React.useEffect" &&
      node.arguments[0]?.getText(tree).includes("handedOverSetupChat")
    ) found = node.arguments[0];
    ts.forEachChild(node, visit);
  };
  visit(tree);
  assert.ok(found, "screen effect");
  const log: unknown[][] = [];
  const context: Record<string, unknown> = {
    shownScreenRef: { current: null }, shownScreen: "brief", screenOpeningRef: { current: null },
    window: { sessionStorage: { getItem: () => null } }, SETUP_CHAT_KEY: "k",
    decodeSetupChat: () => null, legacySetupChatId: () => null, removeConversation: () => {},
    setupHandoffRef: { current: options.handoff }, restoredSetupRef: { current: false },
    handedOverSetupChat, liveChatRef: { current: { ...options.live, busy: true } },
    discardConversation: (id: string) => log.push(["discard", id]),
    newSetupChatStart, reopenedScreenRef: { current: null },
    kickedScreensRef: { current: new Set() }, setupRunRef: { current: 0 },
    setupMessagesRef: { current: [] },
    keepSetupChat: (id: string | null) => log.push(["keep", id]),
    setKickoffScreen: (screen: string) => log.push(["kickoff", screen]),
    setActiveConversation: (id: string | null) => log.push(["active", id]),
    openSetupChat: (saved: unknown, kickoff: string | null) => log.push(["openSetup", saved, kickoff]),
  };
  const code = ts.transpileModule(`(${found!.getText(tree)})`, { compilerOptions: { target: ts.ScriptTarget.ES2022 } }).outputText;
  const effect = new Function(...Object.keys(context), `return ${code}`)(...Object.values(context));
  effect();
  return { log, context };
}

test("the wizard opened by the agent keeps the asking chat as the setup chat, with no new chat", () => {
  const messages = [{ role: "user", content: "set up a run" }];
  const run = screenEffect({ handoff: { id: "c1" }, live: { id: "c1", messages } });
  assert.deepEqual(run.log, [["keep", "c1"], ["kickoff", "brief"]]);
  assert.equal((run.context.setupMessagesRef as { current: unknown }).current, messages);
  assert.equal((run.context.setupHandoffRef as { current: unknown }).current, null);
});

test("a wizard the user opened, or opened after a chat switch, starts its own setup chat as before", () => {
  const messages = [{ role: "user", content: "hi" }];
  for (const handoff of [null, { id: "c1" }]) {
    const run = screenEffect({ handoff, live: { id: "c2", messages } });
    assert.deepEqual(run.log, [["active", null], ["openSetup", null, "brief"]]);
  }
});

test("leaving /submit before the wizard mounts drops the setup mark", () => {
  const tree = parsed(panel);
  let found: ts.Node | undefined;
  const visit = (node: ts.Node) => {
    if (
      ts.isCallExpression(node) && node.expression.getText(tree) === "React.useEffect" &&
      node.arguments[1]?.getText(tree) === "[pathname]"
    ) found = node.arguments[0];
    ts.forEachChild(node, visit);
  };
  visit(tree);
  assert.ok(found, "pathname effect");
  const code = ts.transpileModule(`(${found!.getText(tree)})`, { compilerOptions: { target: ts.ScriptTarget.ES2022 } }).outputText;
  const run = (pathname: string) => {
    const setupHandoffRef = { current: { id: "c1" } as { id: string } | null };
    new Function("pathname", "opensSetup", "setupHandoffRef", `return ${code}`)(pathname, opensSetup, setupHandoffRef)();
    return setupHandoffRef.current;
  };
  assert.deepEqual(run("/submit"), { id: "c1" });
  assert.equal(run("/runs"), null);
});

test("Send reads the ready media and the wait reason for the draft's own file cards (SKY-782)", () => {
  const calls: string[] = [];
  const cards = (files: { id: string }[]) => files.map((f) => f.id).join();
  const submit = expression(panel, "handleSubmit", {
    draft: "see report.pdf",
    lineComments: [],
    composeTurn: expression(composeTurnFile, "composeTurn", {
      splitPastes: () => ({ files: [{ name: "report.pdf", id: "c-1" }] }),
      toast: { info: (text: string) => calls.push(`toast ${text}`) },
      msg: (key: string) => key,
    }),
    datasetDraft: {},
    modelTags: [],
    modelParts: [],
    asMessage,
    compacting: false,
    chatMedia: {
      ready: (files: { id: string }[]) => (calls.push(`ready ${cards(files)}`), null),
      blocked: (files: { id: string }[]) => (calls.push(`blocked ${cards(files)}`), "wait"),
    },
  });
  submit();
  assert.deepEqual(calls, ["ready c-1", "blocked c-1", "toast wait"]);
});

test("a confirmed dataset card stores its file's original under the card's id (SKY-782)", () => {
  for (const webChat of [false, true]) {
    const calls: unknown[][] = [];
    const file = { name: "qa.xlsx" };
    let uploads: ReadonlySet<string> = new Set();
    const confirm = expression(panel, "handleDatasetConfirm", {
      webChat,
      setConfirmedUploadCalls: (update: (c: ReadonlySet<string>) => ReadonlySet<string>) =>
        (uploads = update(uploads)),
      draftId: "d-1",
      datasetDraft: { attach: (...args: unknown[]) => (calls.push(["attach", ...args]), "card-1") },
      addOriginals: (...args: unknown[]) => calls.push(["addOriginals", ...args]),
    });
    confirm("call-1", { fileName: "qa.xlsx" }, file);
    assert.deepEqual(
      calls,
      webChat
        ? []
        : [
            ["attach", { fileName: "qa.xlsx" }, "call-1", "d-1"],
            ["addOriginals", [{ file, card: "card-1" }], "d-1"],
          ],
    );
    // The turn drops a confirmed upload card, so it does not split the steps (SKY-783).
    assert.deepEqual([...uploads], webChat ? [] : ["call-1"]);
    // A file that another chat read goes to that chat, also while a web chat shows.
    calls.length = 0;
    confirm(undefined, { fileName: "qa.xlsx" }, file, "d-2");
    assert.deepEqual(calls, [
      ["attach", { fileName: "qa.xlsx" }, undefined, "d-2"],
      ["addOriginals", [{ file, card: "card-1" }], "d-2"],
    ]);
  }
  assert.match(source(panel), /if \(confirmedUploadCalls\.has\(call\.id\)\) return null;/);
  // A read belongs to the draft it started in, and a deleted chat gets none.
  assert.match(source(panel), /useComposerDatasetAttach\(\s*draftId,/);
  assert.match(source(panel), /if \(hasDraft\(chat\)\) handleDatasetConfirm\(/);
  // The composer reads a dataset file itself, except in a hosted chat, where it
  // stays a plain file card (SKY-783).
  assert.match(source(panel), /claimsFile=\{webChat \? undefined : isDatasetFile\}/);
  assert.match(source(panel), /onAttachFile=\{attachComposerDataset\}/);
});

// Run the panel's handleSubmit with a pending dataset card (SKY-780).
function datasetSubmit(options: {
  staging?: boolean;
  compacting?: boolean;
  media?: { kind: string }[];
  draft?: string;
  answers?: string;
  modelTags?: { value: string; label: string; at?: [number, number][] }[];
  modelParts?: [number, number][];
  noCard?: boolean;
  sendFails?: boolean;
  refused?: "ready" | "failed";
  late?: UserInputRequestPayload[];
  states?: Record<string, unknown>;
}) {
  const calls: unknown[][] = [];
  const shown = (message: unknown) => show(message as Message);
  const toast = {
    info: (text: string) => calls.push(["toast", text]),
    error: (text: string) => calls.push(["error", text]),
  };
  const submit = expression(panel, "handleSubmit", {
    refusesCli: () => false,
    startElsewhereRef: { current: null },
    localMenu: {
      refusal: options.refused ? new Error("no such model") : null,
      cliList: options.refused ?? "ready",
      reload: () => calls.push(["reload"]),
    },
    draft: options.draft ?? "use it <card>",
    modelTags: options.modelTags ?? [],
    modelParts: options.modelParts ?? [],
    tagsAfter,
    lineComments: [],
    chatMedia: {
      ready: () => options.media ?? [],
      filePaths: () => [],
      blocked: () => null,
      clear: () => calls.push(["clear media"]),
    },
    composeTurn: expression(composeTurnFile, "composeTurn", {
      splitPastes: () => ({ files: [] }),
      withFilePaths: (text: string) => text,
      joinLineComments: (text: string) => text,
      toast,
      moveTags,
      asMessage,
      changed,
      formatMsg: (key: string, params: { count?: number; tag?: string }) =>
        `${key}:${params.count ?? params.tag}`,
      msg: (key: string) => key,
    }),
    toast,
    msg: (key: string) => key,
    commentsReady: () => true,
    compacting: options.compacting ?? false,
    datasetDraft: {
      staging: () => options.staging ?? false,
      take: () => (calls.push(["take"]), options.noCard ? null : { override: { staged_dataset_id: "s1" } }),
    },
    sendAfterRender: (...args: unknown[]) => calls.push(["sendAfterRender", shown(args[0]), ...args.slice(1)]),
    agent: { lateInputs: options.late ?? [], pendingInputs: [], send: (...args: unknown[]) => (calls.push(["send", shown(args[0]), ...args.slice(1)]), !options.sendFails) },
    setDraft: (text: string) => calls.push(["setDraft", text]),
    clearLineComments: () => {},
    asked: options.answers ? { questions: [] } : null,
    askAnswers: [],
    streaming: false,
    withAnswersSoFar: (_questions: unknown, _answers: unknown, typed: Message) =>
      changed(typed, (text) => `${options.answers}\n\n${text}`),
    inputStates: options.states ?? {},
    withLatePicks,
  });
  submit();
  return calls;
}

test("Send with a dataset card sends the text, the override and the media after a render (SKY-780)", () => {
  const media = [{ kind: "image" }];
  assert.deepEqual(datasetSubmit({ media }), [
    ["take"],
    ["sendAfterRender", "use it <card>", { staged_dataset_id: "s1" }, { media }],
    ["setDraft", ""],
    ["clear media"],
  ]);
});

test("Send with no dataset card sends at once (SKY-780)", () => {
  const media = [{ kind: "image" }];
  assert.deepEqual(datasetSubmit({ noCard: true, media }), [
    ["take"],
    ["send", "use it <card>", undefined, { media }],
    ["setDraft", ""],
    ["clear media"],
  ]);
});

const late: UserInputRequestPayload = {
  requestId: "q1",
  questions: [
    { id: "a", question: "Which one?", header: "", options: [{ label: "This", description: "" }], multiSelect: false },
    { id: "b", question: "And then?", header: "", options: [], multiSelect: false },
  ],
};
// The first question has a pick and the second one is on screen.
const lateStates = { q1: { answers: [{ picks: ["This"], other: "" }], step: 1 } };
const PICKED = "> ⟦Which one?⟧\n⟦This⟧\n\n";

test("Send under a late question names the question that the text answers", () => {
  assert.equal(datasetSubmit({ noCard: true, late: [late] })[1]![1], "> ⟦Which one?⟧\nuse it <card>");
});

test("a message sent mid-turn carries the picks of a late question, then closes its card", () => {
  const calls: unknown[][] = [];
  const queue = Object.fromEntries(
    ["steer", "queue", "interruptWith"].map((name) => [name, (message: Message) => calls.push([name, show(message)])]),
  );
  const make = (lateInputs: unknown[]) =>
    expression(panel, "midTurn", {
      withLineComments: (controls: unknown) => controls,
      agent: { midTurn: queue },
      lineComments: [],
      clearLineComments: () => {},
      lateInputs,
      inputStates: lateStates,
      inputLate: true,
      withLatePicks,
      carriesPicks,
      msg: (key: string) => key,
      closeLateInputs: () => calls.push(["close"]),
    })();
  for (const name of ["steer", "queue", "interruptWith"]) {
    for (const text of ["stop there", "/Users/me/app", "⟦/goal ship⟧ it"]) {
      calls.length = 0;
      make([late])[name](written(text));
      assert.deepEqual(calls, [[name, `${PICKED}> ⟦And then?⟧\n${text}`], ["close"]]);
    }
    // A slash command goes alone, and the card keeps the picks for the next message.
    calls.length = 0;
    make([late])[name]("/goal ship it");
    assert.deepEqual(calls, [[name, "/goal ship it"]]);
  }
  assert.equal(make([]), queue);
});

test("a prompt from another feature and a picked folder take the picks of a late question along", async () => {
  const sent: string[] = [];
  const withPicks = expression(panel, "withPicks", {
    withLatePicks,
    lateInputs: [late],
    inputStates: lateStates,
    msg: (key: string) => key,
  });
  const picksScope = { agentSend: (message: Message) => sent.push(show(message)), withPicks, maySend: true };
  const sendWithPicks = expression(panel, "sendWithPicks", { ...picksScope, refusesCli: () => false });
  const refused = expression(panel, "sendWithPicks", { ...picksScope, refusesCli: () => true });
  assert.deepEqual([refused("x"), sent], [false, []]);
  const readOnly = expression(panel, "sendWithPicks", { ...picksScope, maySend: false, refusesCli: () => false });
  assert.deepEqual([readOnly("x"), sent], [false, []], "a link that only reads sends nothing");
  const listeners: Record<string, (event: unknown) => void> = {};
  const scope = {
    ...picksScope,
    sendWithPicks,
    window: { addEventListener: (name: string, fn: (event: unknown) => void) => (listeners[name] = fn) },
  };
  const queued = { ...scope, AGENT_PROMPT_EVENT: "prompt", takeQueuedAgentPrompt: () => "ask" };
  // While a picked chat loads, the prompt waits: it must not go to the chat before it.
  runEffect("takeQueuedAgentPrompt", { ...queued, openingChat: true });
  assert.deepEqual([sent, listeners.prompt], [[], undefined]);
  runEffect("takeQueuedAgentPrompt", { ...queued, openingChat: false });
  runEffect("FOLDER_PICKED_EVENT", {
    ...scope,
    FOLDER_PICKED_EVENT: "folder",
    agentConversationId: "c1",
    setChatWorkspace: async () => true,
    setWorkspaceOverride: () => {},
    formatMsg: () => "picked",
  });
  listeners.folder!({ detail: { path: "/tmp/x" } });
  await new Promise((resolve) => setTimeout(resolve));
  assert.deepEqual(sent, [`${PICKED}ask`, `${PICKED}picked`]);
  // Retry, Edit and Regenerate add them too (LA-c-2).
  let retried: unknown;
  expression(panel, "retryWithPicks", {
    agentRetry: (...args: unknown[]) => (retried = args),
    withPicks,
  })(true);
  assert.deepEqual(retried, [true, withPicks]);
  assert.match(
    source(panel),
    /editAndResend=\{\(index, content, tags\) => \{\s*if \(refusesCli\(tags\)\) return false;\s*const sent = withPicks\(content\);\s*return agent\.editAndResend\(index, sent, /,
  );
  assert.doesNotMatch(source(panel), /: agent\.retry\b/);
  // Run plan and the answers to the agent's own questions go the same way.
  assert.doesNotMatch(source(panel), /agent\.send\((answersMessage|DECLINED_ANSWER)|agentSend\(`/);
});

test("a refused Send with media and no dataset card keeps the draft (SKY-780)", () => {
  assert.deepEqual(datasetSubmit({ noCard: true, sendFails: true, media: [{ kind: "image" }] }), [
    ["take"],
    ["send", "use it <card>", undefined, { media: [{ kind: "image" }] }],
    ["toast", "agent.media.wait_compact"],
  ]);
});

test("Send with a CLI model that the chat's account does not have keeps the draft", () => {
  assert.deepEqual(datasetSubmit({ refused: "ready" }), [["error", "no such model"]]);
  // The list did not load, so Send also loads it again.
  assert.deepEqual(datasetSubmit({ refused: "failed" }), [["error", "no such model"], ["reload"]]);
});

test("Send waits while the dataset rows stage and keeps the draft (SKY-780)", () => {
  assert.deepEqual(datasetSubmit({ staging: true }), [["toast", "agent.media.uploading"]]);
});

test("a /compact with an image keeps the dataset card for a later Send (SKY-780)", () => {
  assert.deepEqual(datasetSubmit({ compacting: true, media: [{ kind: "image" }] }), [
    ["toast", "agent.media.wait_compact"],
  ]);
});

test("Send passes the tagged models, and a /compact or a refused Send keeps them", () => {
  const modelTags = [{ value: "codex-cli/gpt", label: "GPT-6", at: [[4, 10]] as [number, number][] }];
  assert.deepEqual(datasetSubmit({ noCard: true, draft: "ask @GPT-6", modelTags })[1], [
    "send",
    "ask @GPT-6",
    undefined,
    { modelTags },
  ]);
  assert.deepEqual(datasetSubmit({ compacting: true, modelTags }), [
    ["toast", "agent.model_tags.wait_compact"],
  ]);
  assert.deepEqual(datasetSubmit({ noCard: true, sendFails: true, modelTags }).at(-1), [
    "toast",
    "agent.model_tags.wait_compact",
  ]);
});

test("Send moves the places that the user did not write with the text, with and without a dataset card", () => {
  const draft = "  /name $deploy ";
  const modelParts: [number, number][] = [[2, 15]];
  for (const noCard of [true, false]) {
    const calls = datasetSubmit({ noCard, draft, modelParts, late: [late] });
    assert.equal(calls[1]![1], "> ⟦Which one?⟧\n⟦/name $deploy⟧");
  }
});

test("Send moves each tag with its text: the space before it goes, picked answers come first", () => {
  const tag = { value: "codex-cli/gpt", label: "GPT-6" };
  const sent = (answers?: string) =>
    datasetSubmit({
      noCard: true,
      answers,
      draft: "  ask @GPT-6 ",
      modelTags: [{ ...tag, at: [[6, 12]] }],
    }).find(([name]) => name === "send");
  for (const answers of [undefined, "Asked: @GPT-6"]) {
    const [, message, , options] = sent(answers) as [string, string, unknown, { modelTags: { at: [number, number][] }[] }];
    const [start, end] = options.modelTags[0]!.at[0]!;
    assert.equal(message.slice(start, end), "@GPT-6");
    assert.equal(start, message.lastIndexOf("@GPT-6"));
  }
});

test("a mid-turn Send with the dataset card goes through handleSubmit, not the queue (SKY-780)", () => {
  const submitted: string[] = [];
  let ready = true;
  let refused = false;
  const accepts = expression(panel, "acceptsMidTurn", {
    asWritten,
    commentsReady: () => ready,
    datasetDraft: { holds: (text: string) => text.includes("<card>") },
    handleSubmit: () => submitted.push("submit"),
    pendingInput: null,
    inputLate: false,
    modelTags: [],
    refusesCli: () => refused,
    startElsewhereRef: { current: null },
  });
  assert.equal(accepts("plain text"), true);
  refused = true;
  assert.equal(accepts("plain text"), false, "the organization does not allow the CLI");
  refused = false;
  assert.equal(accepts("use it <card>"), false);
  assert.deepEqual(submitted, ["submit"]);
  // Steer, queue and interrupt all ask here, so none takes a comment whose line is gone.
  ready = false;
  assert.equal(accepts("plain text"), false);
  assert.match(source(panel), /acceptsMidTurn=\{acceptsMidTurn\}/);
});

test("a dataset card that left the draft unsent reopens its tool card (SKY-780)", () => {
  const confirmedDatasetCallsRef = { current: new Set(["call-1", "call-2"]) };
  let cards: Record<string, number> = { "call-1": 1 };
  let uploads: ReadonlySet<string> = new Set(["call-1", "call-2"]);
  const reopen = expression(panel, "reopenDatasetCard", {
    confirmedDatasetCallsRef,
    setConfirmedUploadCalls: (update: (c: ReadonlySet<string>) => ReadonlySet<string>) =>
      (uploads = update(uploads)),
    setReopenedCards: (update: (c: Record<string, number>) => Record<string, number>) => (cards = update(cards)),
  });
  reopen("call-1");
  assert.deepEqual([...confirmedDatasetCallsRef.current], ["call-2"]);
  assert.deepEqual([...uploads], ["call-2"], "the turn shows the reopened card again");
  assert.deepEqual(cards, { "call-1": 2 });
  // The new key remounts the card, so it shows its picker again.
  assert.equal(source(panel).match(/key=\{`\$\{call\.id\}:\$\{reopenedCards\[call\.id\] \?\? 0\}`\}/g)?.length, 2);
});

// SKY-1160: in a chat's Setup tab, the agent's own screen move sends the
// chat its next turn (the back request or the new screen's kickoff), as in
// /submit; a move the user makes there sends nothing.
// Run the panel's effect whose body holds ``marker``, with ``context`` as its scope.
function runEffect(marker: string, context: Record<string, unknown>) {
  const tree = parsed(panel);
  let found: ts.Node | undefined;
  const visit = (node: ts.Node) => {
    if (
      ts.isCallExpression(node) && node.expression.getText(tree) === "React.useEffect" &&
      node.arguments[0]?.getText(tree).includes(marker)
    ) found = node.arguments[0];
    ts.forEachChild(node, visit);
  };
  visit(tree);
  assert.ok(found, marker);
  const code = ts.transpileModule(`(${found!.getText(tree)})`, { compilerOptions: { target: ts.ScriptTarget.ES2022 } }).outputText;
  new Function(...Object.keys(context), `return ${code}`)(...Object.values(context))();
}

// The kickoff effect's scope: the raw values, and the panel's own kickoff gate
// computed from them, as the panel computes it for ``turnFollows`` too.
function kickoffScope(raw: Record<string, unknown>): Record<string, unknown> {
  const kickoffDropped = expression(panel, "kickoffDropped", raw);
  return {
    ...raw,
    kickoffDropped,
    kickoffReady: expression(panel, "kickoffReady", { ...raw, kickoffDropped }),
  };
}

test("the panel shows a ready kickoff or a held move as one working turn (SKY-1206)", () => {
  const ready = {
    kickoffScreen: "models",
    framedScreen: "models",
    cloned: false,
    userSpoke: false,
    panelDock: {},
    backgroundBusy: false,
    compacting: false,
  };
  const shown = (raw: Record<string, unknown>, moveHeld = false) => {
    const scope = kickoffScope(raw);
    const turnFollows = setupTurnFollows(expression(panel, "turnFollows", { ...scope, moveHeld }));
    return expression(panel, "shownStreaming", { streaming: false, turnFollows });
  };
  assert.equal(shown(ready), true);
  assert.equal(shown({ ...ready, backgroundBusy: true }), false);
  assert.equal(shown({ ...ready, framedScreen: "brief" }), false);
  assert.equal(shown({ ...ready, cloned: true }), false);
  assert.equal(shown({ ...ready, kickoffScreen: null }), false);
  assert.equal(shown({ ...ready, kickoffScreen: null }, true), true);
  // The thread, the transcript and the presence strip show the held turn; the composer does not.
  const text = source(panel);
  // The value of ``streaming`` in the tag's own props, up to the line that closes the tag.
  const streamingProp = (tag: string) => {
    const start = text.indexOf(`<${tag}\n`);
    assert.ok(start >= 0, tag);
    const props = text.slice(start, start + text.slice(start).search(/\n\s*\/?>\n/));
    return props.match(/\sstreaming=\{([^}]+)\}/)?.[1];
  };
  // While a picked chat loads, the thread shows its skeleton and not the old chat's turn.
  assert.equal(streamingProp("AgentThread"), "shownStreaming && !openingChat");
  assert.equal(streamingProp("ChatTranscript"), "shownStreaming");
  assert.match(text, /<PresenceStrip active=\{shownStreaming && !openingChat\}/);
});

function paneMove(options: {
  from: string;
  to: string;
  nav: unknown;
  userMove?: boolean;
  // The wizard refused the agent's move; its turn ends, then the user moves.
  refused?: boolean;
  // The wizard holds the agent's move while pricing loads; the turn ends
  // before the move lands. With ``refused`` the hold ends with no move.
  held?: boolean;
  // The tool result comes from a chat in the background.
  background?: boolean;
  // Collects the moves the panel asks of the wizard.
  navigated?: unknown[];
  // Screens that already had a kickoff, for example in another chat's Setup tab.
  kicked?: string[];
}) {
  const refs = {
    paneMoveRef: { current: null as unknown },
    screenOpeningRef: { current: null as string | null },
    paneScreenRef: { current: options.from as string | null },
    kickedScreensRef: { current: new Set<string>(options.kicked) },
  };
  const log: unknown[][] = [];
  if (!options.userMove) {
    const handle = expression(panel, "handleToolEnd", {
      ...refs,
      parseAgentNavigation: () => null, opensSetup, setupHandoffRef: { current: null },
      router: { push: () => {} }, SUBMIT_TOOLS: new Set(), CUSTOM_THEME_TOOLS: new Set(),
      wizardCtx: {
        wizardScreen: options.from, wizardInPane: true,
        navigateScreen: (nav: unknown) => options.navigated?.push(nav),
      },
      FORM_TOOLS, SCREEN_MOVE_TOOLS, extractWizardPatch: () => ({}), parseScreenNav: () => options.nav,
      paneTabAction: () => null, openPaneTab: () => {}, requestSetupLaunch: () => {},
    });
    handle({ id: "t1", tool: "go_back_to_screen", status: "ok", own: true, result: {} }, { isActive: !options.background, conversationId: "c1" });
  }
  const turnEnd = (moveHeld: boolean) =>
    runEffect("activeBusy || moveHeld || !paneMoveRef.current", { ...refs, activeBusy: false, moveHeld });
  if (options.held || options.refused) {
    runEffect("paneScreenRef.current = paneScreen", { ...refs, paneScreen: options.from, backRequest, opensWithKickoff, reachedReturnScreen, sendToAgent: () => {}, setKickoffScreen: () => {} });
  }
  if (options.held) turnEnd(true);
  if (options.refused) turnEnd(false);
  runEffect("paneScreenRef.current = paneScreen", {
    ...refs, paneScreen: options.to, backRequest, opensWithKickoff, reachedReturnScreen,
    sendToAgent: (text: string, _files: unknown, opts: unknown) => log.push(["send", text, opts]),
    setKickoffScreen: (screen: string) => log.push(["kickoff", screen]),
  });
  return log;
}

test("in a chat's Setup tab, the agent's go_back_to_screen sends the hidden back request to the chat", () => {
  const nav = { action: "back", from: "metric", screen: "brief", request: "change the metric" };
  assert.deepEqual(paneMove({ from: "metric", to: "brief", nav }), [
    ["send", backRequest("change the metric"), { hidden: true }],
  ]);
});

test("in a chat's Setup tab, the agent's continue gives the new screen its kickoff", () => {
  const nav = { action: "continue", from: "brief", to: "metric" };
  assert.deepEqual(paneMove({ from: "brief", to: "metric", nav }), [["kickoff", "metric"]]);
  // The turn's writes changed the next screen: the screen the wizard shows still gets it.
  assert.deepEqual(paneMove({ from: "brief", to: "plan", nav }), [["kickoff", "plan"]]);
});

test("in a chat's Setup tab, a screen gets its kickoff though another chat's tab already kicked it", () => {
  const nav = { action: "continue", from: "brief", to: "metric" };
  assert.deepEqual(paneMove({ from: "brief", to: "metric", nav, kicked: ["metric"] }), [["kickoff", "metric"]]);
});

test("in a chat's Setup tab, a move the wizard refused does not answer for the user's next move", () => {
  const back = { action: "back", from: "metric", screen: "brief", request: "x" };
  assert.deepEqual(paneMove({ from: "metric", to: "plan", nav: back, refused: true }), []);
  const next = { action: "continue", from: "brief" };
  assert.deepEqual(paneMove({ from: "brief", to: "metric", nav: next, refused: true }), []);
});

test("in a chat's Setup tab, a move the wizard holds past the end of the turn still gets its turn", () => {
  const next = { action: "continue", from: "brief" };
  assert.deepEqual(paneMove({ from: "brief", to: "metric", nav: next, held: true }), [["kickoff", "metric"]]);
  const back = { action: "back", from: "metric", screen: "brief", request: "x" };
  assert.deepEqual(paneMove({ from: "metric", to: "brief", nav: back, held: true }), [
    ["send", backRequest("x"), { hidden: true }],
  ]);
  // The hold ended with no move: the user's next move sends nothing.
  assert.deepEqual(paneMove({ from: "brief", to: "metric", nav: next, held: true, refused: true }), []);
});

test("in a chat's Setup tab, the user's Back while the agent's continue is held sends no kickoff", () => {
  const next = { action: "continue", from: "metric" };
  assert.deepEqual(paneMove({ from: "metric", to: "brief", nav: next, held: true }), []);
});

test("a chat switch clears a Setup tab's move mark before the move effect can send it", () => {
  const text = source(panel);
  const clear = text.indexOf("if (!inPane) return");
  const move = text.indexOf("paneScreenRef.current = paneScreen");
  assert.ok(clear >= 0 && move >= 0 && clear < move);
});

test("the wizard frame reports only an agent move that it holds for pricing", () => {
  const frame = "src/features/submit/components/v2/UnifiedWizard.tsx";
  const held = (waitingOn: unknown) => expression(frame, "moveHeld", { waitingOn });
  assert.deepEqual(
    [held(null), held({ screen: "budget", agent: true }), held({ screen: "budget", agent: false })],
    [false, true, false],
  );
});

test("a held agent move lands without the setup check, and a held user move keeps it (SKY-1206)", () => {
  const frame = "src/features/submit/components/v2/UnifiedWizard.tsx";
  const tree = ts.createSourceFile(
    frame,
    source(frame),
    ts.ScriptTarget.Latest,
    true,
    ts.ScriptKind.TSX,
  );
  let found: ts.Node | undefined;
  const visit = (node: ts.Node) => {
    if (
      ts.isCallExpression(node) &&
      node.expression.getText(tree) === "useEffect" &&
      node.arguments[0]?.getText(tree).includes("setWaitingOn(null)")
    )
      found = node.arguments[0];
    ts.forEachChild(node, visit);
  };
  visit(tree);
  assert.ok(found, "no effect ends the hold");
  const code = ts.transpileModule(`(${found!.getText(tree)})`, {
    compilerOptions: { target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const release = (agent: boolean, repoChecking = false) => {
    const moves: string[] = [];
    new Function(
      "waitingOn",
      "pricing",
      "repoChecking",
      "setWaitingOn",
      "forward",
      "agentForward",
      `return ${code}`,
    )(
      { screen: "budget", agent },
      false,
      repoChecking,
      () => {},
      () => moves.push("forward"),
      () => moves.push("agentForward"),
    )();
    return moves;
  };
  assert.deepEqual(release(true), ["agentForward"]);
  assert.deepEqual(release(false), ["forward"]);
  // The agent's move waits for the app's repository check; the user's press does not.
  assert.deepEqual(release(true, true), []);
  assert.deepEqual(release(false, true), ["forward"]);
});

test("only the agent's Continue waits while the repository check runs (SKY-1289)", () => {
  const frame = "src/features/submit/components/v2/UnifiedWizard.tsx";
  const tree = ts.createSourceFile(
    frame,
    source(frame),
    ts.ScriptTarget.Latest,
    true,
    ts.ScriptKind.TSX,
  );
  let condition: ts.Expression | undefined;
  const visit = (node: ts.Node) => {
    if (ts.isIfStatement(node) && node.thenStatement.getText(tree).includes("setWaitingOn({"))
      condition = node.expression;
    ts.forEachChild(node, visit);
  };
  visit(tree);
  assert.ok(condition, "no move waits");
  const waits = (pricing: boolean, checkSetup: boolean, repoChecking: boolean) =>
    new Function("pricing", "checkSetup", "repoChecking", `return ${condition!.getText(tree)}`)(
      pricing,
      checkSetup,
      repoChecking,
    );
  // checkSetup is false for the agent's Continue and true for the user's.
  assert.equal(waits(false, false, true), true);
  assert.equal(waits(false, true, true), false);
  assert.equal(waits(false, false, false), false);
  assert.equal(waits(true, true, false), true);
});

test("in a chat's Setup tab, a jump that falls back to a plain continue gives the landing screen its kickoff", () => {
  const nav = { action: "continue", from: "brief", to: "overview", jump: true };
  assert.deepEqual(paneMove({ from: "brief", to: "metric", nav }), [["kickoff", "metric"]]);
});

test("in a chat's Setup tab, a screen move from a chat in the background neither moves the tab nor sends a turn", () => {
  const nav = { action: "back", from: "metric", screen: "brief", request: "x" };
  const navigated: unknown[] = [];
  assert.deepEqual(paneMove({ from: "metric", to: "brief", nav, background: true, navigated }), []);
  assert.deepEqual(navigated, []);
  // The same move from the chat on view does move the tab.
  paneMove({ from: "metric", to: "brief", nav, navigated });
  assert.deepEqual(navigated, [nav]);
});

test("a chat switch drops the pending kickoff and move mark of a Setup tab", () => {
  const set: unknown[] = [];
  const paneMoveRef = { current: { to: null } as unknown };
  const screenOpeningRef = { current: "x" as string | null };
  runEffect("if (!inPane) return", {
    inPane: true, paneMoveRef, screenOpeningRef, setKickoffScreen: (v: unknown) => set.push(v),
  });
  assert.deepEqual([set, paneMoveRef.current, screenOpeningRef.current], [[null], null, null]);
});

test("in a chat's Setup tab, a screen move by the user, or to another screen than the agent's, sends nothing", () => {
  assert.deepEqual(paneMove({ from: "brief", to: "metric", nav: null, userMove: true }), []);
  const nav = { action: "back", from: "metric", screen: "brief", request: "x" };
  assert.deepEqual(paneMove({ from: "metric", to: "data", nav }), []);
});

test("the kickoff for a screen of a chat's Setup tab goes out, though no /submit screen shows", () => {
  const sent: unknown[][] = [];
  const context: Record<string, unknown> = {
    kickoffScreen: "eval", framedScreen: "eval",
    cloned: false, userSpoke: false, panelDock: "side", activeBusy: false, backgroundBusy: false,
    compacting: false, setKickoffScreen: () => {}, kickedScreensRef: { current: new Set() },
    kickoffTurnRef: { current: null }, liveChatRef: { current: { messages: [] } }, SCREEN_KICKOFF,
    sendToAgent: (text: string, _files: unknown, opts: unknown) => sent.push([text, opts]),
  };
  // With the chat out of view the kickoff waits: nothing goes out, and it stays pending.
  let cleared = false;
  runEffect(
    "sendToAgent(SCREEN_KICKOFF",
    kickoffScope({
      ...context,
      panelDock: null,
      setKickoffScreen: () => (cleared = true),
    }),
  );
  assert.deepEqual([sent, cleared], [[], false]);
  runEffect("sendToAgent(SCREEN_KICKOFF", kickoffScope(context));
  assert.deepEqual(sent, [[SCREEN_KICKOFF, { hidden: true }]]);
});

test("only a chat's Setup tab marks the turn as setup_tab, so /submit gets no launch tool (SKY-1367)", () => {
  const body = /const effectiveWizard: WizardState = (\(\(\) => \{[\s\S]*?\n {2}\}\)\(\));/.exec(source(panel));
  assert.ok(body, "effectiveWizard");
  const code = ts.transpileModule(body[1], { compilerOptions: { target: ts.ScriptTarget.ES2022 } }).outputText;
  const turn = (wizardCtx: unknown) => new Function("wizardCtx", "wizardState", `return ${code}`)(wizardCtx, undefined);
  const ctx = { state: { job_name: "Run" }, wizardScreen: "overview", screenIssue: null, returnScreen: null, nextScreen: null };
  assert.equal(turn({ ...ctx, wizardInPane: true }).setup_tab, true);
  assert.equal("setup_tab" in turn({ ...ctx, wizardInPane: false }), false);
  assert.equal("setup_tab" in turn({ ...ctx, wizardScreen: null, wizardInPane: true }), false);
});

test("a closed Setup tab's screen scopes the agent but gets no kickoff or move turn", () => {
  const framed = (wizardCtx: unknown) => expression(panel, "framedScreen", { wizardCtx });
  const pane = (wizardCtx: { wizardInPane: boolean }) =>
    expression(panel, "paneScreen", { wizardCtx, framedScreen: framed(wizardCtx) });
  const closed = { wizardScreen: "brief", wizardInPane: true, wizardFramed: false };
  const open = { ...closed, wizardFramed: true };
  assert.deepEqual([framed(closed), pane(closed)], [null, null]);
  assert.deepEqual([framed(open), pane(open)], ["brief", "brief"]);
  assert.equal(framed({ wizardScreen: "brief", wizardInPane: false, wizardFramed: true }), "brief");
  // The closed tab's publisher marks its screen as not framed.
  const frame = source("src/features/submit/components/v2/UnifiedWizard.tsx");
  assert.match(frame, /if \(!framed\) setWizardScreen\?\.\(screen, true, false\);/);
  // A start whose tab closed before its turn ended waits: the closed tab's screen sends no kickoff.
  assert.deepEqual(setupStart({ screens: [pane(closed)] }), []);
  // A pending kickoff whose tab closed is dropped, not sent.
  const sent: unknown[] = [];
  const cleared: unknown[] = [];
  runEffect(
    "sendToAgent(SCREEN_KICKOFF",
    kickoffScope({
      kickoffScreen: "brief",
      framedScreen: framed(closed),
      cloned: false,
      userSpoke: false,
      panelDock: "side",
      activeBusy: false,
      backgroundBusy: false,
      compacting: false,
      setKickoffScreen: (v: unknown) => cleared.push(v),
      kickedScreensRef: { current: new Set() },
      kickoffTurnRef: { current: null },
      liveChatRef: { current: { messages: [] } },
      SCREEN_KICKOFF,
      sendToAgent: (text: string) => sent.push(text),
    }),
  );
  assert.deepEqual([sent, cleared], [[], [null]]);
});

test("a done start with a queued Setup tab is a card; a running or refused start stays a step (SKY-1164)", async () => {
  const { isSetupCardCall } = await import("./tool-results.ts");
  const isPlainStep = expression(panel, "isPlainStep", {
    RICH_CARD_TOOLS: new Set(),
    ASK_USER_TOOL: "ask_user",
    isArtifactTool: () => false,
    isImageGeneration: () => false,
    isSetupCardCall,
    isWizardWrite: () => false,
    isWizardWriteStep: () => true,
    writeBefore: undefined,
    SUBMIT_TOOLS: new Set(), CUSTOM_THEME_TOOLS: new Set(),
  });
  const queued = { result: { status: "queued", tab: { kind: "setup", ref: null, preview: true } } };
  const refused = { result: { status: "error", code: "setup_in_progress" } };
  assert.equal(isPlainStep({ id: "a", tool: "start_optimization", status: "running" }), true);
  assert.equal(isPlainStep({ id: "b", tool: "start_optimization", status: "done", payload: queued }), false);
  assert.equal(isPlainStep({ id: "c", tool: "start_optimization", status: "done", payload: refused }), true);
});

test("a script stands apart from the activity group only when a card is in it (SKY-1390)", () => {
  const isWizardWrite = (tool: string) => tool === "set_field";
  const isPlainStep = (call: { tool: string }) => call.tool === "read_repo_file" || call.tool === "run_code";
  const isScriptCard = expression(panel, "isScriptCard", { isWizardWrite, isPlainStep });
  const stepWith = (...tools: string[]) =>
    expression(panel, "isStepCall", {
      isPlainStep, isScriptCard, isCodeRun: (call: { tool: string }) => call.tool === "run_code",
      subagentCalls: new Map([["r", tools.map((tool) => ({ id: tool, tool }))]]),
    })({ id: "r", tool: "run_code", status: "done" });
  assert.equal(stepWith(), true);
  assert.equal(stepWith("read_repo_file", "set_field"), true);
  assert.equal(stepWith("read_repo_file", "create_artifact"), false);
});

test("a live queued start tells the wizard to read the chat's draft (SKY-1164)", () => {
  // The start sends no field and no pulse; only this call makes the wizard read the draft the start wrote.
  assert.match(
    source(panel),
    /if \(!wizardCtx\) return;\n(?:\s*\/\/.*\n)*\s*if \(tabAction\?\.type === "open" && ev\.tool === "start_optimization"\)\s+\{?\s*wizardCtx\.noteSetupStart\(\);/,
  );
  assert.match(source(wizard), /serverWrites: wizardCtx\?\.setupStartTick \?\? 0,/);
});

// The first screen a start opens comes from no screen, so the move effect
// sends it nothing. Without this kickoff the agent stopped after the start.
function setupStart(options: {
  // The chat the start's tool result came from.
  from?: string;
  // The screen the tab shows at each check, after the start's turn ended.
  screens: (string | null)[];
  busy?: boolean;
  conversation?: string;
}) {
  const setupStartRef = { current: null as string | null };
  const handle = expression(panel, "handleToolEnd", {
    setupStartRef, paneMoveRef: { current: null }, screenOpeningRef: { current: null },
    parseAgentNavigation: () => null, opensSetup, setupHandoffRef: { current: null },
    router: { push: () => {} }, SUBMIT_TOOLS: new Set(), CUSTOM_THEME_TOOLS: new Set(),
    wizardCtx: { wizardScreen: null, wizardInPane: false, noteSetupStart: () => {} },
    FORM_TOOLS, SCREEN_MOVE_TOOLS, extractWizardPatch: () => ({}), parseScreenNav: () => null,
    paneTabAction: () => ({ type: "open", tab: "setup" }), openPaneTab: () => {}, requestSetupLaunch: () => {},
  });
  handle({ id: "t1", tool: "start_optimization", status: "ok", own: true, result: {} }, { isActive: true, conversationId: options.from ?? "c1" });
  const kicked: string[] = [];
  for (const paneScreen of options.screens) {
    runEffect("setupStartRef.current === null", {
      setupStartRef, paneScreen, opensWithKickoff, activeBusy: options.busy ?? false,
      agentConversationId: options.conversation ?? "c1",
      setKickoffScreen: (screen: string) => kicked.push(screen),
    });
  }
  return kicked;
}

test("the screen a start_optimization opens in the chat's Setup tab gets its kickoff once", () => {
  assert.deepEqual(setupStart({ screens: ["brief"] }), ["brief"]);
  // The tab shows its screen only after the start's turn ended.
  assert.deepEqual(setupStart({ screens: [null, "brief", "metric"] }), ["brief"]);
});

test("a start's kickoff waits for its turn to end and stays with its own chat", () => {
  assert.deepEqual(setupStart({ screens: ["brief"], busy: true }), []);
  assert.deepEqual(setupStart({ screens: ["brief"], conversation: "c2" }), []);
  assert.deepEqual(setupStart({ screens: ["check"] }), []);
});

test("a tool call row gets the background shell that its call started", () => {
  const row = source(panel).match(/<CallRow\s+key=[\s\S]*?\/>/)?.[0] ?? "";
  assert.match(row, /shellOf=\{\(c\) => shellsByCall\.get\(c\.id\)\}/);
});

// A ui block's button in an answer (SKY-1315).
function uiButton(options: { uiBusy?: boolean; asked?: boolean; refused?: boolean; lost?: boolean } = {}) {
  const calls: unknown[][] = [];
  const make = expression(panel, "uiActions", {
    uiOff: options.uiBusy ?? false,
    changed,
    joinLineComments: (text: string, comments: string[]) => [text, ...comments].join(" + "),
    lineComments: ["comment"],
    commentsReady: () => !options.lost,
    asked: options.asked ? { questions: ["q"] } : null,
    askAnswers: ["a"],
    withAnswersSoFar: (_q: unknown, answers: string[], typed: string) => `${answers.join()} | ${typed}`,
    sendWithPicks: (text: string) => (calls.push(["send", text]), !options.refused),
    clearLineComments: () => calls.push(["clear comments"]),
    shownChatId: "conv-1",
    isLocalMode: () => false,
    webChat: null,
  });
  const actions = make();
  // Charts in the answer use the shown chat's own sandbox domain (SKY-1337).
  assert.equal(actions.conversationId, "conv-1");
  // Only the Mac app types a code block into a terminal.
  assert.equal(actions.runCommand, undefined);
  actions.send("Compare them");
  return { busy: actions.busy, calls };
}

test("a ui button sends like Send: with the line comments and the answers picked so far", () => {
  assert.deepEqual(uiButton().calls, [["send", "Compare them + comment"], ["clear comments"]]);
  assert.deepEqual(uiButton({ asked: true }).calls, [["send", "a | Compare them + comment"], ["clear comments"]]);
  // A refused turn keeps the comments, as Send keeps its draft.
  assert.deepEqual(uiButton({ refused: true }).calls, [["send", "Compare them + comment"]]);
  // A comment whose line is gone holds the message.
  assert.deepEqual(uiButton({ lost: true }).calls, []);
});

test("a ui button is off while the chat shows the agent working, also while a setup kickoff follows", () => {
  assert.deepEqual(uiButton({ uiBusy: true }), { busy: true, calls: [] });
  const decl = source(panel).match(/const uiBusy = (.+);/)?.[1];
  assert.equal(decl, "activeBusy || shownStreaming");
  assert.match(source(panel), /const uiOff = uiBusy \|\| rewinding \|\| openingChat \|\| !maySend;/);
  assert.match(source(panel), /const shownStreaming = streaming \|\| turnFollows;/);
});

void test("the panel shows an account list that failed", () => {
  assert.match(source(panel), /cliProvider && \(cliAccount \|\| cliAccountsFailed\)/);
});

test("a tagged model holds a message during a reply, but not the answer to a CLI's question", () => {
  const waits = (over: Record<string, unknown>) =>
    jsxProp(panel, "mediaWaiting", {
      chatMedia: { tiles: [] },
      draftFiles: [],
      modelTags: [],
      pendingInput: undefined,
      inputLate: false,
      ...over,
    });
  const modelTags = [{ value: "codex-cli/gpt", label: "GPT" }];
  assert.equal(waits({}), false);
  assert.equal(waits({ modelTags }), true);
  assert.equal(waits({ modelTags, pendingInput: { requestId: "r" } }), false);
  // Under a late question, typed text is a normal message.
  assert.equal(waits({ modelTags, pendingInput: { requestId: "r" }, inputLate: true }), true);
  assert.equal(waits({ draftFiles: ["a.csv"], pendingInput: { requestId: "r" } }), true);
});

test("Send takes a message with any number of tagged models", () => {
  const modelTags = Array.from({ length: 30 }, (_, i) => ({ value: `m${i}`, label: `m${i}` }));
  assert.equal(datasetSubmit({ noCard: true, modelTags })[1]?.[0], "send");
});

test("a pick in the model menu is the user action that lists the picked CLI", () => {
  const calls: string[] = [];
  const pick = expression(panel, "pickModel", {
    setAgentModel: (model: string) => calls.push(`set ${model}`),
    listPickedCli: (model: string) => calls.push(`list ${model}`),
  });
  pick("antigravity/default");
  assert.deepEqual(calls, ["set antigravity/default", "list antigravity/default"]);
  const text = source(panel);
  assert.match(text, /onChange=\{pickModel\}/);
  // `/model` picks through the rule that a new chat's own model also uses.
  assert.match(text, /chooseModel\(value\);\s+listPickedCli\(value\);/);
  assert.match(text, /const chooseModel = \(value: string\) => \{\s+setAgentModel\(value\);/);
});

test("the @ list has models in a normal chat and none in the setup chat", () => {
  const models = (setupChat: boolean) =>
    expression(panel, "mentionModels", {
      setupChat,
      modelMentions: () => [],
      localMenu: { side: "local", models: [] },
      catalogModels: [],
      slashPick: undefined,
      msg: (key: string) => key,
      MENU_GROUP_LABELS: { credits: "credits" },
    })();
  assert.deepEqual(models(false), []);
  assert.equal(models(true), undefined);
});

test("the panel lists no account skills in a setup chat or in a chat of another user", () => {
  const text = source(panel);
  assert.match(text, /const guestChat = React\.useSyncExternalStore\(\s*watchGuestChats,\s*\(\) => isGuestChat\(agentConversationId\)/);
  assert.match(text, /useLocalSkills\([^;]*setupChat \|\| guestChat,\s*\);/);
});
