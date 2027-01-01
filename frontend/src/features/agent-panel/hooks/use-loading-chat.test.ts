import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { mock, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import ts from "typescript";

// Node cannot resolve the `@/` alias.
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (!specifier.startsWith("@/")) return nextResolve(specifier, context);
    return nextResolve(new URL(`../../../${specifier.slice(2)}.ts`, import.meta.url).href, context);
  },
});

const { useLoadingChat } = await import("./use-loading-chat.ts");
const { cliCommands, commandsWhileOpening } = await import("../lib/cli-commands.ts");
const { useWait } = await import("@/shared/hooks/use-wait");
const { expectedWait } = await import("@/shared/lib/wait-estimate");
const { resetLayoutHintsForTests } = await import("@/shared/lib/layout-hint");
const { createRoot } = await import("react-dom/client");

type Answer = Awaited<ReturnType<Parameters<typeof useLoadingChat>[1]>>;

const file = new URL("../components/GeneralistPanel.tsx", import.meta.url);
const panel = ts.createSourceFile("panel.tsx", readFileSync(file, "utf8"), ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);

/** The panel's own callback `name`, without the component around it. */
function panelCallback(name: string, context: Record<string, unknown>) {
  let found: ts.Node | undefined;
  const visit = (node: ts.Node) => {
    if (ts.isVariableDeclaration(node) && node.name.getText(panel) === name)
      found = (node.initializer as ts.CallExpression).arguments[0];
    ts.forEachChild(node, visit);
  };
  visit(panel);
  assert.ok(found, name);
  const code = ts.transpileModule(`(${found.getText(panel)})`, {
    compilerOptions: { target: ts.ScriptTarget.ES2022 },
  }).outputText;
  return new Function(...Object.keys(context), `return ${code}`)(...Object.values(context));
}

/** The panel's own value of the variable `name`, as source. */
function panelVariable(name: string): ts.Expression {
  let found: ts.Expression | undefined;
  const visit = (node: ts.Node) => {
    if (ts.isVariableDeclaration(node) && node.name.getText(panel) === name) found = node.initializer;
    ts.forEachChild(node, visit);
  };
  visit(panel);
  assert.ok(found, name);
  return found;
}

/** What the panel's own expression that `find` picks gives, without the component around it. */
function panelValue(
  find: (node: ts.Node) => ts.Node | undefined,
  context: Record<string, unknown>,
) {
  let found: ts.Node | undefined;
  const visit = (node: ts.Node) => {
    found ??= find(node);
    ts.forEachChild(node, visit);
  };
  visit(panel);
  assert.ok(found);
  return new Function(...Object.keys(context), `return (${found.getText(panel)})`)(
    ...Object.values(context),
  );
}

/** What the composer gets while `agent` still holds the chat before the picked one. */
function composerOver(loadingChat: string | null, messages: unknown[]) {
  const openingChat = panelValue(
    (node) =>
      ts.isVariableDeclaration(node) && node.name.getText(panel) === "openingChat"
        ? node.initializer
        : undefined,
    { loadingChat, linkedChat: "a", agent: { messages } },
  );
  const context = {
    openingChat,
    rewinding: false,
    activeBusy: true,
    composerMidTurn: "old chat's queue",
    msg: (key: string) => key,
    chatMedia: { blocked: () => null },
    draftFiles: [],
  };
  const prop = (name: string) =>
    panelValue((node) => {
      if (!ts.isJsxSelfClosingElement(node) || node.tagName.getText(panel) !== "Composer") return;
      for (const attribute of node.attributes.properties)
        if (
          ts.isJsxAttribute(attribute) &&
          attribute.name.getText(panel) === name &&
          attribute.initializer &&
          ts.isJsxExpression(attribute.initializer)
        )
          return attribute.initializer.expression;
    }, context);
  return {
    sendBlocked: prop("sendBlocked"),
    streaming: prop("streaming"),
    midTurn: prop("midTurn"),
  };
}

/** The real hook under the panel's real pick of a chat; the test gives the server's answers. */
async function mount() {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  const log = { opened: [] as string[], active: [] as string[], given: [] as string[], toasts: [] as string[] };
  const live = new Set<string>();
  const answers: ((answer: Answer) => void)[] = [];
  const signals: (AbortSignal | undefined)[] = [];
  const starts: ((() => void) | undefined)[] = [];
  const read = (_id: string, signal?: AbortSignal, onAnswer?: () => void) => {
    signals.push(signal);
    starts.push(onAnswer);
    return new Promise<Answer>((resolve) => answers.push(resolve));
  };
  let caught = 0;
  const drafts = {
    current: {
      catchDraft: () => {
        const n = ++caught;
        return (id: string) => void log.given.push(`${id} from pick ${n}`);
      },
    },
  };
  const seen = {} as { hook: ReturnType<typeof useLoadingChat> };
  function Panel({ inSetup }: { inSetup: boolean }) {
    const hook = useLoadingChat(inSetup, read, drafts);
    panelValue(
      (node) =>
        ts.isVariableDeclaration(node) && node.name.getText(panel) === "loadWait"
          ? node.initializer
          : undefined,
      { useWait, panelDock: {}, ...hook },
    );
    React.useLayoutEffect(() => {
      seen.hook = hook;
    });
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  const show = (inSetup = false) =>
    React.act(async () => root.render(React.createElement(Panel, { inSetup })));
  await show();
  const { asPick, getConversation, loadConversation, dropLoad } = seen.hook;
  const handlePickConversation = panelCallback("handlePickConversation", {
    getConversation, loadConversation, dropLoad,
    pathnameRef: { current: "/chat" }, CHAT_PATH: "/chat", navigator: { onLine: true },
    agent: {
      activateConversation: (id: string) => live.has(id),
      openConversation: (id: string, _: unknown, at: { savedAt: string }) => log.opened.push(`${id} ${at.savedAt}`),
    },
    hideKickoffs: (messages: unknown) => messages,
    store: { setActiveId: (id: string) => log.active.push(id), markSeen: () => {} },
    setWorkspaceOverride: () => {}, rememberEnvironment: () => {}, noteMissedReply: () => {}, noteForkSource: () => {},
    toast: { error: (text: string) => log.toasts.push(text) }, msg: (key: string) => key,
  });
  const pick = panelCallback("openHere", { preloadMessageMarkdown: () => {}, asPick, handlePickConversation });
  const answer = (n: number, value: Answer) => React.act(async () => answers[n - 1](value));
  return {
    log,
    signals,
    starts,
    live,
    seen,
    show,
    pick: (id: string) => React.act(async () => pick(id)),
    /** Answer request `n` (from 1); the chat's date names the request. */
    ok: (n: number) =>
      answer(n, { detail: { messages: [], updatedAt: `answer ${n}` } as unknown as Answer["detail"], missing: false }),
    fail: (n: number) => answer(n, { detail: null, missing: false }),
    gone: (n: number) => answer(n, { detail: null, missing: true }),
    unmount: () => React.act(async () => root.unmount()),
  };
}

test("when two chats load, only the last one opens, whatever order the answers come in", async () => {
  for (const order of [[1, 2], [2, 1]]) {
    const p = await mount();
    await p.pick("a");
    await p.pick("b");
    assert.equal(p.seen.hook.loadingChat, "b");
    for (const n of order) {
      await p.ok(n);
      if (n === 1 && order[0] === 1) {
        assert.equal(p.seen.hook.loadingChat, "b");
        assert.deepEqual(p.log.opened, []);
      }
    }
    assert.equal(p.seen.hook.loadingChat, null);
    assert.deepEqual(p.log, { opened: ["b answer 2"], active: ["b"], given: ["b from pick 2"], toasts: [] });
    await p.unmount();
  }
});

test("a failed load ends the loading, opens nothing and takes no draft", async () => {
  const p = await mount();
  await p.pick("a");
  await p.fail(1);
  assert.equal(p.seen.hook.loadingChat, null);
  await p.pick("a");
  assert.equal(p.seen.hook.loadingChat, "a");
  await p.gone(2);
  assert.equal(p.seen.hook.loadingChat, null);
  assert.deepEqual([p.log.opened, p.log.active, p.log.given], [[], [], []]);
  assert.deepEqual(p.log.toasts, ["sidebar.chats.open_failed", "agent.tool.chat_tab.error.chat_not_found"]);
  await p.unmount();
});

test("while a picked chat loads over an open one, no message can go to the open one", async () => {
  for (const end of ["ok", "fail"] as const) {
    const p = await mount();
    await p.pick("a");
    // The old chat has messages and a running turn, so both Send and a mid-turn message must stop.
    assert.deepEqual(composerOver(p.seen.hook.loadingChat, ["old"]), {
      sendBlocked: "shared.agent.ui_loading",
      streaming: false,
      midTurn: undefined,
    });
    await p[end](1);
    assert.equal(p.seen.hook.loadOpened, end === "ok");
    assert.deepEqual(composerOver(p.seen.hook.loadingChat, ["old"]), {
      sendBlocked: null,
      streaming: true,
      midTurn: "old chat's queue",
    });
    await p.unmount();
  }
});

test("while a picked chat loads, a slash command does nothing to the chat before it", () => {
  const own = ["name", "compact", "clone", "share", "thinking", "new", "resume", "settings"].map(
    (name) => ({ name, description: name, options: [{ value: "v", label: "v" }], current: "v" }),
  );
  const slash = (openingChat: boolean, cliProvider: string | null) => {
    const texts = { described: {}, instead: {}, screens: { delete: "delete" }, terminalOnly: String, noControl: String };
    const { commands } = panelCallback("slash", {
      openingChat,
      cliProvider,
      cliCommands,
      commandsWhileOpening,
      slashCommands: own,
      runSlash: () => {},
      cliCommandList: null,
      cliCommandTexts: () => texts,
      cliCaps: new Set(["plan_mode"]),
      runCliLabel: String,
      rewinding: false,
      msg: (key: string) => key,
      formatMsg: (key: string) => key,
    })() as { commands: ReturnType<typeof commandsWhileOpening> };
    // The composer shows a command's notice in place of the command.
    return (name: string) => {
      const command = commands.find((c) => (c.as ?? c.name) === name);
      assert.ok(command, name);
      return { notice: command.notice, options: command.options?.length };
    };
  };
  const blocked = { notice: "shared.agent.ui_loading", options: undefined };
  const web = slash(true, null);
  for (const name of ["name", "compact", "clone", "share", "thinking"])
    assert.deepEqual(web(name), blocked, name);
  for (const name of ["new", "resume", "settings"])
    assert.deepEqual(web(name), { notice: undefined, options: 1 }, name);
  assert.equal(slash(false, null)("name").notice, undefined);
  // The CLI's own delete command opens the dialog that deletes the chat on view.
  assert.deepEqual(slash(true, "codex-cli")("delete"), blocked);
  assert.equal(slash(false, "codex-cli")("delete").notice, undefined);
});

test("while a picked chat loads, the bar has no chip or menu that changes the chat before it", () => {
  const bar = (name: "barStart" | "barEnd", openingChat: boolean) => {
    let found: ts.Expression | undefined;
    const visit = (node: ts.Node) => {
      if (
        ts.isJsxAttribute(node) &&
        node.name.getText(panel) === name &&
        node.initializer &&
        ts.isJsxExpression(node.initializer)
      )
        found = node.initializer.expression;
      ts.forEachChild(node, visit);
    };
    visit(panel);
    const value = name === "barEnd" ? panelVariable("modelMenuNode") : found!;
    const code = ts.transpileModule(`(${value.getText(panel)})`, {
      compilerOptions: { target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.React },
    }).outputText;
    const parts = ["WorkspaceChip", "ComputerChip", "McpScopeButton", "ComposerModelMenu", "BarBone", "ConfirmDialog", "AddSecretDialog", "FloatingDevice", "FloatingBrowser"];
    const context: Record<string, unknown> = {
      React,
      openingChat,
      showsPlace: true,
      composerKeys: {},
      setupChat: false,
      store: {},
      previousWorktree: () => null,
      environment: { of: () => null },
      agent: { messages: [] },
      localMenu: {},
      deletingChat: null,
      msg: (key: string) => key,
      isLocalMode: () => true,
      mcpScope: { shown: true },
      engineOn: true,
      drafts: { pastedSecrets: new Map() },
      chatComputer: {},
      startingDraft: null,
    };
    for (const part of parts) context[part] = part;
    const free = ["forkPlaceQuestion", "worktreeQuestion", "worktreeSetup", "refreshWorktrees", "savedChat", "emptyChatWorktrees", "shownWorkspace", "changeWorkspace", "webChat", "agentConversationId", "modelMenuRef", "pickModel", "keyModels", "cliProvider", "cliAccount", "cliAccountsFailed", "modelMenuLists", "draftId", "addingSecret", "setAddingSecret", "openedDevice", "startedThere", "storeSecret"];
    for (const name of free) context[name] = undefined;
    const node = new Function(...Object.keys(context), `return ${code}`)(...Object.values(context));
    const names: unknown[] = [];
    const walk = (child: React.ReactNode) => {
      if (!React.isValidElement<{ children?: React.ReactNode }>(child)) return;
      if (child.type !== React.Fragment) names.push(child.type);
      React.Children.forEach(child.props.children, walk);
    };
    walk(node);
    return names;
  };
  assert.deepEqual(bar("barStart", false), ["WorkspaceChip", "ComputerChip", "McpScopeButton"]);
  assert.deepEqual(bar("barStart", true), ["BarBone"]);
  // The dialogs and the floating device and browser stay: only the model menu gives way.
  const beside = ["ConfirmDialog", "AddSecretDialog", "FloatingDevice", "FloatingBrowser"];
  // The span has no box: it only tells the effort key where the menu is.
  assert.deepEqual(bar("barEnd", false), ["span", "ComposerModelMenu", ...beside]);
  assert.deepEqual(bar("barEnd", true), ["BarBone", ...beside]);
});

test("a pick of another chat during a load teaches only the time of the chat that opened", async (t) => {
  let now = 0;
  t.mock.method(performance, "now", () => now);
  t.mock.method(Date, "now", () => now);
  const p = await mount();
  Object.assign(globalThis, { localStorage: window.localStorage });
  window.localStorage.clear();
  resetLayoutHintsForTests();
  await p.pick("a");
  now = 10_000;
  await p.pick("b");
  now = 12_000;
  await p.ok(2);
  assert.equal(expectedWait("chat-open"), 2_000);
  await p.pick("c");
  now = 20_000;
  await p.fail(3);
  assert.equal(expectedWait("chat-open"), 2_000, "a failed load teaches nothing");
  await p.unmount();
});

test("New chat while a picked chat loads frees the composer, and the late answer opens nothing", async () => {
  const p = await mount();
  await p.pick("b");
  const steps: string[] = [];
  const newChat = panelCallback("handleNewConversation", {
    // No pop-out window: it would keep its own chat.
    keepsNew: () => false,
    newChatHref: () => "",
    dropLoad: p.seen.hook.dropLoad,
    agent: { newSession: () => steps.push("new session") },
    store: { setActiveId: (id: string | null) => steps.push(`active ${id}`) },
    setDraftWorkspace: () => {},
    resetEnvironment: () => {},
  });
  await React.act(async () => newChat());
  assert.equal(p.seen.hook.loadingChat, null);
  await p.ok(1);
  assert.deepEqual(steps, ["new session", "active null"]);
  assert.deepEqual(p.log, { opened: [], active: [], given: [], toasts: [] });
  await p.unmount();
});

test("a turn that ends under the skeleton ends as usual, and its reply stays unread", () => {
  const seen = (openingChat: boolean, activeBusy: boolean) =>
    panelValue(
      (node) =>
        ts.isCallExpression(node) && node.expression.getText(panel) === "useSeenOnLeave"
          ? node
          : undefined,
      {
        useSeenOnLeave: (_id: string, busy: boolean, shown: boolean) => ({ busy, shown }),
        openingChat,
        activeBusy,
        shownChatId: "old",
        panelDock: "right",
        store: {},
        isMarkedUnread: () => false,
      },
    );
  assert.deepEqual(seen(false, true), { busy: true, shown: true });
  // The hook marks no chat seen for a turn that ends while the chat does not show.
  assert.deepEqual(seen(true, true), { busy: true, shown: false });
  assert.deepEqual(seen(true, false), { busy: false, shown: false });
});

test("a load that the user left does not say that it failed", async () => {
  const p = await mount();
  await p.pick("a");
  await p.pick("b");
  await p.fail(1);
  await p.ok(2);
  assert.deepEqual([p.log.opened, p.log.toasts], [["b answer 2"], []]);
  await p.unmount();
});

test("only a picked chat has a time limit, so Send never waits for an answer that does not come", async () => {
  const p = await mount();
  await p.pick("a");
  await React.act(async () => void p.seen.hook.loadConversation("setup"));
  assert.deepEqual(p.signals.map((signal) => signal instanceof AbortSignal), [true, false]);
  await p.unmount();
});

test("the limit is for the wait before the answer starts, and each end of a load clears it", async () => {
  mock.timers.enable({ apis: ["setTimeout"] });
  try {
    const p = await mount();
    // The first never answers; the second starts its answer in time and then needs long to arrive.
    for (const id of ["a", "b", "c", "d"]) await p.pick(id);
    mock.timers.tick(29_000);
    p.starts[1]!();
    await p.fail(3);
    await p.ok(4);
    mock.timers.tick(60_000);
    assert.deepEqual(p.signals.map((signal) => signal!.aborted), [true, false, false, false]);
    await p.unmount();
  } finally {
    mock.timers.reset();
  }
});

test("a chat picked two times opens one time, with the text typed since the first pick", async () => {
  const cases: [string, ("ok" | "fail" | "gone")[], number[], string][] = [
    ["the first fails, then the second answers", ["fail", "ok"], [1, 2], "a answer 2"],
    ["the second answers, then the first fails", ["fail", "ok"], [2, 1], "a answer 2"],
    ["the second answers, then the first", ["ok", "ok"], [2, 1], "a answer 2"],
    ["the first answers, then the second", ["ok", "ok"], [1, 2], "a answer 1"],
    ["the first answers, and the second never does", ["ok", "ok"], [1], "a answer 1"],
    ["the second answers, and the first never does", ["ok", "ok"], [2], "a answer 2"],
    ["the first answers, then the second fails", ["ok", "fail"], [1, 2], "a answer 1"],
    ["the second fails, then the first answers", ["ok", "fail"], [2, 1], "a answer 1"],
  ];
  for (const [name, results, order, opened] of cases) {
    const p = await mount();
    await p.pick("a");
    await p.pick("a");
    for (const n of order) {
      await p[results[n - 1]](n);
      // The first answer that has the chat opens it at once.
      const open = results[n - 1] === "ok" || p.log.opened.length > 0;
      assert.equal(p.seen.hook.loadingChat, open ? null : "a", name);
    }
    assert.equal(p.seen.hook.loadingChat, null, name);
    assert.deepEqual(p.log, { opened: [opened], active: ["a"], given: ["a from pick 1"], toasts: [] }, name);
    await p.unmount();
  }
});

test("a chat picked two times ends its loading only when both requests fail", async () => {
  for (const order of [[1, 2], [2, 1]]) {
    const p = await mount();
    await p.pick("a");
    await p.pick("a");
    await (order[0] === 1 ? p.fail(1) : p.gone(2));
    assert.equal(p.seen.hook.loadingChat, "a");
    await (order[1] === 1 ? p.fail(1) : p.gone(2));
    assert.equal(p.seen.hook.loadingChat, null);
    assert.deepEqual([p.log.opened, p.log.active, p.log.given], [[], [], []]);
    await p.unmount();
  }
});

test("A, B, A opens the last A when the first A fails or answers late", async () => {
  for (const first of ["fail", "gone", "ok"] as const) {
    for (const order of [[1, 2, 3], [3, 2, 1]]) {
      const p = await mount();
      for (const id of ["a", "b", "a"]) await p.pick(id);
      for (const n of order) await (n === 1 ? p[first](1) : p.ok(n));
      assert.deepEqual(p.log, { opened: ["a answer 3"], active: ["a"], given: ["a from pick 3"], toasts: [] });
      await p.unmount();
    }
  }
});

test("a new chat, the setup or a chat that is still open drops the load, so its late answer opens nothing", async () => {
  const p = await mount();
  await p.pick("a");
  await React.act(async () => p.seen.hook.dropLoad());
  await p.ok(1);

  await p.pick("a");
  await p.show(true);
  assert.equal(p.seen.hook.loadingChat, null);
  await p.ok(2);
  await p.show(false);

  await p.pick("a");
  p.live.add("b");
  await p.pick("b");
  assert.equal(p.seen.hook.loadingChat, null);
  await p.ok(3);
  assert.deepEqual(p.log, { opened: [], active: ["b"], given: [], toasts: [] });
  await p.unmount();
});

test("a read that is not a pick gets its answer, shows no loading and keeps the load", async () => {
  const p = await mount();
  await p.pick("a");
  const { getConversation, loadConversation } = p.seen.hook;
  let reload: unknown;
  let setup: unknown;
  await React.act(async () => {
    void getConversation("c").then((detail) => (reload = detail));
    void loadConversation("a").then((chat) => (setup = chat));
  });
  assert.equal(p.seen.hook.loadingChat, "a");
  await p.ok(2);
  await p.gone(3);
  assert.equal((reload as { updatedAt: string }).updatedAt, "answer 2");
  assert.deepEqual(setup, { detail: null, missing: true });
  await p.ok(1);
  assert.deepEqual(p.log.opened, ["a answer 1"]);
  await p.unmount();
});
