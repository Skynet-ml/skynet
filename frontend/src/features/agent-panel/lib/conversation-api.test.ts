import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";

// The stubs replace the `@/` modules that need a browser or the API; the rest load as they are.
const stubs: Record<string, string> = {
  "@/shared/ui/agent/message-time": "export const parseMessageTime = () => undefined;",
  "@/shared/ui/agent/turn-stats": "export const parseTurnStats = () => undefined;",
  "@/shared/lib/thinking-segments": "export const parseThinkingRows = () => undefined;",
  "@/shared/lib/paired-may": "export const pairedMay = () => true;",
  "@/shared/lib/runtime-env": "export const getRuntimeEnv = () => ({}); export const isLocalMode = () => false;",
  "@/features/local-engine": "export class EngineError extends Error {} export const forkEngineChat = 0;",
  // No chat is in the local engine here; `conversation-api.engine.test.ts` has those.
  "@/features/local-engine/chats":
    "export const isKnownEngineChat = () => false;" +
    ["copyReadMarks", "deleteEngineChat", "engineChatResumed", "engineSummary", "followEngineChats", "holdEngineChatMark", "knownEngineChat", "knownEngineChats", "linkEngineChats", "mergeEngineChats", "noteEngineChat", "patchEngineChat", "regenerateEngineTitle", "planRewind", "readEngineChat", "runRewind", "searchEngineChats", "setEngineChatUnread", "turnAfter"]
      .map((name) => `export const ${name} = 0;`)
      .join(""),
  "./engine-history": "export const engineRows = 0;",
  "./engine-media": "export const engineMedia = 0;",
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
    if (specifier.startsWith("@/")) {
      return nextResolve(new URL(`../../../${specifier.slice(2)}.ts`, import.meta.url).href, context);
    }
    if (specifier.startsWith("./") && !specifier.endsWith(".ts")) {
      return nextResolve(`${specifier}.ts`, context);
    }
    return nextResolve(specifier, context);
  },
});

const { deleteConversation, getSharedChat, isArchivedChat, isChatDeleting, listConversations, previewRewind, rewindConversation, toSummary } =
  await import("./conversation-api.ts");

const { isGuestChat, watchGuestChats } = await import("./guest-chats.ts");

const { BACKGROUND_WAKE, hideKickoffs } = await import("./screen-agent.ts");
const { chatWindow } = await import("./compaction.ts");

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

test("toSummary reads the repositories that the user added, only next to a GitHub repository (SKY-1409)", () => {
  const extra_repositories = [
    { repository: "acme/site", repo_branch: "dev" },
    { repository: "Acme/Ranker", repo_branch: null },
    { repository: " " },
    null,
  ];
  const github = { repo_provider: "github", repository: "acme/ranker", repo_path: null };
  assert.deepEqual(toSummary({ ...ROW, workspace: github, extra_repositories }).workspace?.extras, [
    { repository: "acme/site", branch: "dev" },
  ]);
  const local = { repo_provider: "local", repository: null, repo_path: "/Users/me/ranker" };
  assert.equal(toSummary({ ...ROW, workspace: local, extra_repositories }).workspace?.extras, undefined);
  assert.equal(toSummary({ ...ROW, workspace: null, extra_repositories }).workspace, null);
});

test("toSummary reads the mark of a sandbox start, and an older server's row has none", () => {
  assert.equal(toSummary({ ...ROW, start_mark: "7:ab" }).startMark, "7:ab");
  assert.equal(toSummary({ ...ROW, start_mark: null }).startMark, null);
  assert.equal(toSummary(ROW).startMark, null);
});

test("toSummary reads the source of a fork, and an older server's row has none", () => {
  assert.equal("forkedFrom" in toSummary(ROW), false);
  assert.equal(toSummary({ ...ROW, forked_from: null }).forkedFrom, null);
  const forked_from = { id: "c0", title: "Tune", user_turns: 2 };
  assert.deepEqual(toSummary({ ...ROW, forked_from }).forkedFrom, { id: "c0", title: "Tune", userTurns: 2 });
  assert.equal(toSummary({ ...ROW, forked_from }, "hosted").forkedFrom?.id, "hosted:c0");
  assert.equal(toSummary({ ...ROW, forked_from: { ...forked_from, id: null } }).forkedFrom?.id, null);
  assert.equal(toSummary({ ...ROW, forked_from: { id: "c0" } }).forkedFrom, null);
});

test("a chat list without previews asks the server to skip them, and a search still gets them", async () => {
  const asked: string[] = [];
  const { fetch } = globalThis;
  globalThis.fetch = async (url) => {
    asked.push(new URL(String(url), "http://api.test").search);
    return Response.json([]);
  };
  try {
    await listConversations({ previews: false });
    await listConversations({ q: "a b", previews: false });
    await listConversations({ q: "a b" });
    await listConversations();
  } finally {
    globalThis.fetch = fetch;
  }
  assert.deepEqual(asked, ["?previews=false", "?q=a+b&previews=false", "?q=a+b", ""]);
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

test("a load tells when its answer starts, before the whole chat is there", async (t) => {
  let send!: ReadableStreamDefaultController<Uint8Array>;
  const body = new ReadableStream<Uint8Array>({ start: (c) => void (send = c) });
  t.mock.method(globalThis, "fetch", async () => new Response(body));
  let started!: () => void;
  const start = new Promise<void>((resolve) => (started = resolve));
  let done = false;
  const load = loadConversation("c-slow", undefined, started).finally(() => (done = true));
  await start;
  assert.equal(done, false);
  send.enqueue(new TextEncoder().encode(JSON.stringify(loaded(OLD))));
  send.close();
  assert.equal((await load).missing, false);
  assert.ok((await load).detail);
});

test("an adoption holds until the pane takes it", () => {
  adoptPaneTabs("c-new");
  assert.equal(readPaneTabs().adopted, "c-new");
  assert.equal(readPaneTabs().tabs.has("c-new"), true);
  takeAdopted();
  assert.equal(readPaneTabs().adopted, null);
});

test("a deleted chat ends its computer access and drops its draft, and a failed delete does not", async () => {
  const ended: string[] = [];
  const forgotten: string[] = [];
  const realFetch = globalThis.fetch;
  let status = 500;
  Object.assign(globalThis, {
    fetch: async () => new Response(null, { status }),
    window: {
      skynetDesktop: { computer: { chatEnded: async (chat: string) => ended.push(chat) } },
      dispatchEvent: (e: CustomEvent<string>) => forgotten.push(`${e.type} ${e.detail}`),
    },
  });
  try {
    assert.equal(await deleteConversation("c1"), false);
    assert.deepEqual(ended, []);
    assert.deepEqual(forgotten, [], "a failed delete keeps the draft");
    status = 204;
    const deleting = deleteConversation("c1");
    assert.equal(isChatDeleting("c1"), true);
    assert.equal(await deleting, true);
    assert.equal(isChatDeleting("c1"), false);
    assert.deepEqual(ended, ["c1"]);
    assert.deepEqual(forgotten, ["composer-draft:deleted c1"]);
    // A list read from before the delete answers after it.
    const raw = (id: string) => ({ id, title: id, pinned: false, created_at: "", updated_at: "" });
    Object.assign(globalThis, { fetch: async () => Response.json([raw("c1"), raw("c2")]) });
    assert.deepEqual((await listConversations())?.map((row) => row.id), ["c2"]);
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

test("an old stored tag loads with its place when that is certain, and else not at all", async () => {
  const realFetch = globalThis.fetch;
  const tag = { value: "codex-cli/gpt", label: "GPT-6 · Codex" };
  const turn = (content: string) => ({
    role: "user",
    content,
    created_at: ROW.created_at,
    model_tags: [tag],
  });
  const messages = [turn("ask @GPT-6 now"), turn("ask GPT-6 now")];
  globalThis.fetch = async () =>
    Response.json({ role: "viewer", owner: "a", conversation: { ...ROW, messages } });
  try {
    const shared = await getSharedChat("t");
    assert.deepEqual(
      shared?.conversation.messages.map((m) => m.modelTags),
      [[{ ...tag, at: [[4, 10]] }], undefined],
    );
  } finally {
    globalThis.fetch = realFetch;
  }
});

test("toSummary counts background work only when some runs", () => {
  assert.equal(toSummary({ ...ROW, background_running: 2 }).backgroundRunning, 2);
  assert.equal("backgroundRunning" in toSummary({ ...ROW, background_running: 0 }), false);
});

test("a loaded or shared chat notes its tool names under its own id only", async (t) => {
  const { knownTools } = await import("./known-tools.ts");
  const chat = (id: string, tool: string) => ({
    ...ROW,
    id,
    messages: [
      { role: "assistant", content: "x", tool_calls: [{ id: "t", tool: `old_${id}`, status: "done" }], created_at: ROW.created_at },
    ],
    tool_names: [tool],
  });
  const replies = [chat("tools-a", "tool_a"), { role: "viewer", owner: "bob", conversation: chat("tools-b", "tool_b") }];
  t.mock.method(globalThis, "fetch", async () => Response.json(replies.shift()));
  const { detail } = await loadConversation("tools-a");
  const shared = await getSharedChat("token");
  assert.deepEqual([...knownTools("tools-a").keys()], ["tool_a"]);
  assert.deepEqual([...knownTools("tools-b").keys()], ["tool_b"]);
  // An old chat's stored calls stay in its messages, where the panel reads their tools.
  assert.equal(detail?.messages[0]?.toolCalls?.[0]?.tool, "old_tools-a");
  assert.equal(shared?.conversation.messages[0]?.toolCalls?.[0]?.tool, "old_tools-b");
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

test("the history that the app sends of a compacted chat is the one that the server reads from the store (SKY-1714)", async () => {
  // The same rows and the same result as `_ROWS` and `_SENT` in the backend's `test_turn_idempotency.py`.
  const at = { created_at: "2026-11-01T00:00:00Z" };
  const call = (id: string, tool: string, status: string, payload: object) => ({ id, tool, status, payload });
  const messages = [
    { ...at, id: 1, role: "user", content: "old" },
    { ...at, id: 2, role: "assistant", content: "old reply" },
    {
      ...at, id: 3, role: "user", content: "see שלום", model_parts: [[0, 3]],
      media: [{ id: "m1", name: "a.png", kind: "image" }], compaction: { summary: " The old part. ", kept_turns: 0 },
    },
    {
      ...at, id: 4, role: "assistant", content: "", tool_calls: [
        call("t1", "read_file", "done", { result: { text: "שלום", lines: [1, 2] } }),
        call("t2", "read_file", "error", { result: null }),
        call("t3", "exec_command", "error", { arguments: {} }),
        call("s1", "run_code", "done", { kind: "code", result: "out" }),
        call("t4", "read_file", "done", { parentId: "s1", result: "inside" }),
        call("s2", "run_code", "done", { kind: "code", stopped: true }),
        call("t5", "read_file", "done", { parentId: "s2", result: "before the cut" }),
        call("t6", "submit", "done", { result: 1 }),
      ],
    },
    { ...at, id: 5, role: "user", content: "and this", steer: true },
    { ...at, id: 6, role: "assistant", content: " " },
    { ...at, id: 7, role: "user", content: BACKGROUND_WAKE },
    { ...at, id: 8, role: "assistant", content: "done" },
  ];
  const real = globalThis.fetch;
  globalThis.fetch = (async () => Response.json({ ...ROW, messages })) as typeof fetch;
  try {
    const { detail } = await loadConversation("c1");
    const sent = chatWindow(hideKickoffs(detail!.messages));
    assert.equal(sent.summary, "The old part.");
    const cutOff = "This call was cut off before it ended. It may have taken effect: check first.";
    const cutScript =
      "This script was cut off before it ended. It can have made more calls than the ones listed before it. " +
      "Check what it changed before you repeat a change.";
    assert.deepEqual(sent.turns, [
      { role: "user", content: "see שלום", id: 3, model_parts: [[0, 3]], media: [{ name: "a.png", kind: "image" }] },
      {
        role: "assistant", content: "", id: 4, tool_calls: [
          { tool: "read_file", status: "done", result: '{"text":"שלום","lines":[1,2]}' },
          { tool: "read_file", status: "error", result: "null" },
          { tool: "exec_command", status: "error", result: `"${cutOff}"` },
          { tool: "run_code", status: "done", result: '"out"' },
          { tool: "read_file", status: "done", result: '"before the cut"' },
          { tool: "run_code", status: "done", result: `"${cutScript}"` },
        ],
      },
      { role: "user", content: "and this", id: 5 },
      { role: "user", content: BACKGROUND_WAKE, id: 7 },
      { role: "assistant", content: "done", id: 8 },
    ]);
  } finally {
    globalThis.fetch = real;
  }
});

test("a read of a chat notes the turn that runs, and forgets it when it ended", async () => {
  const { runningTurn } = await import("./stream-events.ts");
  const real = globalThis.fetch;
  try {
    for (const turn_id of ["7", null, "8", undefined]) {
      globalThis.fetch = (async () => Response.json({ ...ROW, turn_id, messages: [] })) as typeof fetch;
      await loadConversation("c1");
      assert.equal(runningTurn("c1"), turn_id ?? null);
    }
  } finally {
    globalThis.fetch = real;
  }
});

test("a rewind asks for the turns it keeps, and a refusal names its reason", async (t) => {
  const calls: unknown[] = [];
  let next = () => Response.json({ conversation: true, files: true });
  t.mock.method(globalThis, "fetch", async (url: unknown, init?: RequestInit) => {
    calls.push([init?.method, String(url).split("/conversations/")[1], init?.body ?? null]);
    return next();
  });
  assert.deepEqual(await previewRewind("c1", 2), { conversation: true, files: true });
  assert.equal(await rewindConversation("c1", 2, true), null);
  assert.deepEqual(calls, [
    ["GET", "c1/rewind?user_turns=2", null],
    ["POST", "c1/rewind", JSON.stringify({ user_turns: 2, restore_files: true })],
  ]);
  const refuse = (status: number, code: string) => {
    next = () => Response.json({ code }, { status });
  };
  for (const [status, code, shown] of [
    [409, "agent.rewind.running", "agent.rewind.running"],
    [409, "agent.rewind.unsupported", "agent.rewind.unsupported"],
    [409, "agent.rewind.files_unavailable", "agent.rewind.files_unavailable"],
    [502, "agent.rewind.files_failed", "agent.rewind.files_failed"],
    [404, "agent.conversation.not_found", "agent.rewind.failed"],
  ] as const) {
    refuse(status, code);
    assert.equal(await rewindConversation("c1", 0, false), shown);
    assert.deepEqual(await previewRewind("c1", 0), { error: shown });
  }
  next = () => {
    throw new TypeError("offline");
  };
  assert.equal(await rewindConversation("c1", 0, false), "agent.rewind.failed");
});

test("a chat leaves the archive when a later message changes it", () => {
  const archivedAt = "2026-01-02T00:00:00Z";
  assert.equal(isArchivedChat({ archivedAt: null, updatedAt: archivedAt }), false);
  assert.equal(isArchivedChat({ archivedAt, updatedAt: "2026-01-01T00:00:00Z" }), true);
  assert.equal(isArchivedChat({ archivedAt, updatedAt: "2026-01-03T00:00:00Z" }), false);
});

test("a saved notice with no text gets the words of its kind, and an unknown kind stays out", async () => {
  const realFetch = globalThis.fetch;
  const notices = ["session_restarted", "x_new", "approval_ended"].map((kind) => ({ kind, level: "info", message: "" }));
  const messages = [{ role: "assistant", content: "hi", created_at: ROW.created_at, notices }];
  globalThis.fetch = async () => Response.json({ role: "viewer", owner: "a", conversation: { ...ROW, messages } });
  try {
    const shown = (await getSharedChat("t"))!.conversation.messages;
    assert.deepEqual(
      shown[0]!.notices?.map((n) => n.message),
      ["agent.cli.session_restarted", "agent.cli.approval_ended"],
    );
  } finally {
    globalThis.fetch = realFetch;
  }
});
