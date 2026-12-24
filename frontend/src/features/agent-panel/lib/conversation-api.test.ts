import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";

// toSummary needs only sourceKey; the other `@/` imports are stubbed so the module loads.
const stubs: Record<string, string> = {
  "@/shared/ui/agent/message-time": "export const parseMessageTime = () => undefined;",
  "@/shared/ui/agent/turn-stats": "export const parseTurnStats = () => undefined;",
  "@/shared/lib/thinking-segments": "export const parseThinkingRows = () => undefined;",
  "@/shared/lib/runtime-env": "export const getRuntimeEnv = () => ({});",
  "@/shared/lib/messages": "export const msg = (key) => key;",
  "@/shared/lib/api":
    "export const apiUrl = (p) => p; export const fetchWithAuthRetry = (...a) => fetch(...a);" +
    "export const hostedRunsAvailable = () => false; export const webPicked = () => false;",
  "@/shared/lib/api-route":
    "export const sourceKey = (s, id) => (s === 'hosted' ? 'hosted:' + id : id);" +
    "export const parseSourceKey = (k) => ({ source: 'local', id: k });",
};
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (stubs[specifier]) {
      return { shortCircuit: true, url: `data:text/javascript,${encodeURIComponent(stubs[specifier])}` };
    }
    if (specifier.startsWith("./") && !specifier.endsWith(".ts")) {
      return nextResolve(`${specifier}.ts`, context);
    }
    return nextResolve(specifier, context);
  },
});

const { deleteConversation, getSharedChat, toSummary } = await import("./conversation-api.ts");

const { isGuestChat, watchGuestChats } = await import("./guest-chats.ts");

const { BACKGROUND_WAKE } = await import("./screen-agent.ts");

const ROW = {
  id: "c1",
  title: "Tune the prompt",
  pinned: false,
  archived_at: null,
  created_at: "2026-11-01T00:00:00Z",
  updated_at: "2026-11-02T00:00:00Z",
};

test("toSummary reads a GitHub repository and a local folder as the chat's workspace", () => {
  assert.deepEqual(
    toSummary({ ...ROW, workspace: { repo_provider: "github", repository: "acme/ranker", repo_path: null } })
      .workspace,
    { provider: "github", repository: "acme/ranker", path: null, branch: null },
  );
  assert.deepEqual(
    toSummary({
      ...ROW,
      workspace: { repo_provider: "github", repository: "acme/ranker", repo_path: null, repo_branch: "dev" },
    }).workspace,
    { provider: "github", repository: "acme/ranker", path: null, branch: "dev" },
  );
  assert.deepEqual(
    toSummary({ ...ROW, workspace: { repo_provider: "local", repository: null, repo_path: "/Users/me/ranker" } })
      .workspace,
    { provider: "local", repository: null, path: "/Users/me/ranker", branch: null },
  );
});

test("toSummary reads the mark of a sandbox start, and an older server's row has none", () => {
  assert.equal(toSummary({ ...ROW, start_mark: "7:ab" }).startMark, "7:ab");
  assert.equal(toSummary({ ...ROW, start_mark: null }).startMark, null);
  assert.equal(toSummary(ROW).startMark, null);
});

test("toSummary reads a missing, null or malformed workspace as no workspace", () => {
  assert.equal(toSummary(ROW).workspace, null);
  assert.equal(toSummary({ ...ROW, workspace: null }).workspace, null);
  assert.equal(
    toSummary({ ...ROW, workspace: { repo_provider: "svn", repository: "a/b", repo_path: null } }).workspace,
    null,
  );
  assert.equal(
    toSummary({ ...ROW, workspace: { repo_provider: "github", repository: " ", repo_path: null } }).workspace,
    null,
  );
  assert.equal(
    toSummary({ ...ROW, workspace: { repo_provider: "local", repository: null, repo_path: null } }).workspace,
    null,
  );
});

const { loadConversation, savePaneTabs } = await import("./conversation-api.ts");
const { adoptPaneTabs, notePaneTabs, paneTabsLoadMark, readPaneTabs, takeAdopted } = await import(
  "./pane-tabs-api.ts"
);

// Each PATCH waits until the test answers it, in any order.
// `answer` answers the oldest held request, or the one at `which`; `body` replaces the row.
type Answer = (ok: boolean, body?: unknown, which?: number) => void;
async function withHeldSaves(run: (answer: Answer) => Promise<void>) {
  const realFetch = globalThis.fetch;
  const held: Array<(response: Response) => void> = [];
  globalThis.fetch = () => new Promise<Response>((resolve) => held.push(resolve));
  const answer: Answer = (ok, body = ROW, which = 0) =>
    held.splice(which, 1)[0]?.(ok ? Response.json(body) : new Response("no", { status: 500 }));
  try {
    await run(answer);
  } finally {
    globalThis.fetch = realFetch;
  }
}
const OLD = { tabs: [], active: "library" };
// A chat whose load, with no save around it, read `tabs`.
const seed = (chatKey: string, tabs: unknown) =>
  notePaneTabs(chatKey, tabs, paneTabsLoadMark(chatKey));
// A conversation GET that reads `tabs`.
const loaded = (tabs: unknown) => ({ ...ROW, messages: [], pane_tabs: tabs });
const X = { tabs: [], active: "tasks" };
const Y = { tabs: [], active: null };

test("savePaneTabs shows the tabs while the save runs and drops them if it fails", async () => {
  await withHeldSaves(async (answer) => {
    const first = savePaneTabs("c-fail", X);
    assert.deepEqual(readPaneTabs().tabs.get("c-fail"), X);
    answer(false);
    assert.equal(await first, false);
    assert.equal(readPaneTabs().tabs.has("c-fail"), false);

    seed("c-fail", OLD);
    const saved = savePaneTabs("c-fail", X);
    answer(true);
    assert.equal(await saved, true);
    const failed = savePaneTabs("c-fail", Y);
    assert.deepEqual(readPaneTabs().tabs.get("c-fail"), Y);
    answer(false);
    assert.equal(await failed, false);
    assert.deepEqual(readPaneTabs().tabs.get("c-fail"), X);
  });
});

test("two saves that both fail leave the tabs the server holds", async () => {
  await withHeldSaves(async (answer) => {
    seed("c-two", OLD);
    const first = savePaneTabs("c-two", X);
    const second = savePaneTabs("c-two", Y);
    answer(false);
    assert.equal(await first, false);
    assert.deepEqual(readPaneTabs().tabs.get("c-two"), Y);
    answer(false);
    assert.equal(await second, false);
    assert.deepEqual(readPaneTabs().tabs.get("c-two"), OLD);
  });
});

test("an older save that answers first falls back to the newer save that runs", async () => {
  await withHeldSaves(async (answer) => {
    seed("c-order", OLD);
    const first = savePaneTabs("c-order", X);
    const second = savePaneTabs("c-order", Y);
    answer(true);
    await first;
    assert.deepEqual(readPaneTabs().tabs.get("c-order"), Y);
    answer(false);
    await second;
    assert.deepEqual(readPaneTabs().tabs.get("c-order"), X);
  });
});

test("a load during a save does not hide the tabs that the save then holds", async () => {
  await withHeldSaves(async (answer) => {
    seed("c-load", OLD);
    const save = savePaneTabs("c-load", X);
    // The GET of a return to the chat answers before the PATCH, with the old tabs.
    const load = loadConversation("c-load");
    answer(true, loaded(OLD), 1);
    await load;
    assert.deepEqual(readPaneTabs().tabs.get("c-load"), X);
    answer(true);
    assert.equal(await save, true);
    assert.deepEqual(readPaneTabs().tabs.get("c-load"), X);
  });
});

test("a load that read before a save answers after it does not undo the save", async () => {
  await withHeldSaves(async (answer) => {
    // The load starts while the save runs.
    seed("c-late", OLD);
    const save = savePaneTabs("c-late", X);
    const load = loadConversation("c-late");
    answer(true);
    assert.equal(await save, true);
    answer(true, loaded(OLD));
    await load;
    assert.deepEqual(readPaneTabs().tabs.get("c-late"), X);

    // The load starts before the save.
    const early = loadConversation("c-late");
    const next = savePaneTabs("c-late", Y);
    answer(true, ROW, 1);
    assert.equal(await next, true);
    answer(true, loaded(X));
    await early;
    assert.deepEqual(readPaneTabs().tabs.get("c-late"), Y);

    // A load with no save around it shows what the server holds.
    const fresh = loadConversation("c-late");
    answer(true, loaded(OLD));
    await fresh;
    assert.deepEqual(readPaneTabs().tabs.get("c-late"), OLD);
  });
});

test("an adoption holds until the pane takes it", () => {
  adoptPaneTabs("c-new");
  assert.equal(readPaneTabs().adopted, "c-new");
  assert.equal(readPaneTabs().tabs.has("c-new"), true);
  takeAdopted();
  assert.equal(readPaneTabs().adopted, null);
});

test("a deleted chat ends its computer access, and a failed delete does not", async () => {
  const ended: string[] = [];
  const realFetch = globalThis.fetch;
  let status = 500;
  Object.assign(globalThis, {
    fetch: async () => new Response(null, { status }),
    window: { skynetDesktop: { computer: { chatEnded: async (chat: string) => ended.push(chat) } } },
  });
  try {
    assert.equal(await deleteConversation("c1"), false);
    assert.deepEqual(ended, []);
    status = 204;
    assert.equal(await deleteConversation("c1"), true);
    assert.deepEqual(ended, ["c1"]);
  } finally {
    globalThis.fetch = realFetch;
    Reflect.deleteProperty(globalThis, "window");
  }
});

test("a shared chat hides the turn that the app started when background work ended", async () => {
  const realFetch = globalThis.fetch;
  const turn = (role: string, content: string) => ({ role, content, created_at: ROW.created_at });
  const messages = [turn("user", "hi"), turn("user", BACKGROUND_WAKE), turn("assistant", "done")];
  globalThis.fetch = async () =>
    Response.json({ role: "viewer", owner: "a", conversation: { ...ROW, messages } });
  try {
    const shared = await getSharedChat("t");
    assert.deepEqual(
      shared?.conversation.messages.map((m) => !!m.hidden),
      [false, true, false],
    );
  } finally {
    globalThis.fetch = realFetch;
  }
});

test("the saved start of a sandbox shows on the turn's reply, also when the turn has none", async () => {
  const realFetch = globalThis.fetch;
  const steps = [
    { id: "repository", state: "done" },
    { id: "setup", state: "failed", problem: "no such package" },
  ];
  const user = (content: string, start_steps: unknown = null) => ({
    role: "user",
    content,
    start_steps,
  });
  const reply = { role: "assistant", content: "done" };
  const shown = async (messages: unknown[]) => {
    globalThis.fetch = async () => Response.json({ ...ROW, messages });
    const { detail } = await loadConversation("c-steps");
    return detail?.messages.map((m) => [m.role, m.content, m.startSteps]);
  };
  try {
    assert.deepEqual(await shown([user("a", steps), reply]), [
      ["user", "a", undefined],
      ["assistant", "done", steps],
    ]);
    assert.deepEqual(await shown([user("a", steps)]), [
      ["user", "a", undefined],
      ["assistant", "", steps],
    ]);
    assert.deepEqual(await shown([user("a", steps), user("b"), reply]), [
      ["user", "a", undefined],
      ["assistant", "", steps],
      ["user", "b", undefined],
      ["assistant", "done", undefined],
    ]);
    for (const none of [null, [], "bad"]) {
      assert.deepEqual(await shown([user("a", none)]), [["user", "a", undefined]]);
    }
  } finally {
    globalThis.fetch = realFetch;
  }
});

test("a load tells a guest's chat from the reader's own", async () => {
  const realFetch = globalThis.fetch;
  let told = 0;
  const stop = watchGuestChats(() => (told += 1));
  const load = async (id: string, more: Record<string, unknown>) => {
    globalThis.fetch = async () => Response.json({ ...ROW, messages: [], ...more });
    await loadConversation(id);
    return isGuestChat(id);
  };
  try {
    assert.equal(isGuestChat("c-shared"), false);
    assert.equal(await load("c-shared", { owned: false }), true);
    assert.equal(told, 1);
    assert.equal(await load("c-own", { owned: true }), false);
    // An older server does not send the field.
    assert.equal(await load("c-old", {}), false);
    assert.equal(isGuestChat("c-shared"), true);
    assert.equal(isGuestChat(null), false);
  } finally {
    stop();
    globalThis.fetch = realFetch;
  }
});
