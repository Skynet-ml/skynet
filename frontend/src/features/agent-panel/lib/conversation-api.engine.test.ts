/** The chat calls for chats that the local engine holds: real merge, fold and plan code, fake server and engine. */
import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { registerHooks } from "node:module";
import { beforeEach, test } from "node:test";

type Json = Record<string, unknown>;
interface Call {
  method: string;
  path: string;
  body: unknown;
}
const world = {
  calls: [] as Call[],
  engine: [] as unknown[][],
  /** `METHOD path` to the answer; 404 without one. */
  server: new Map<string, { status?: number; body?: unknown }>(),
  /** `group.method` to the answer. */
  answers: new Map<string, (...args: never[]) => unknown>(),
  push: (_chats: unknown[]) => {},
  end: () => {},
  events: 0,
  stored: new Map<string, string>(),
  files: new Map<string, () => Promise<Blob>>(),
};
Object.assign(globalThis, {
  world,
  window: {
    localStorage: {
      getItem: (key: string) => world.stored.get(key) ?? null,
      setItem: (key: string, value: string) => world.stored.set(key, value),
    },
    dispatchEvent: () => {
      world.events += 1;
    },
  },
});

const stubs: Record<string, string> = {
  "@/shared/lib/paired-may": "export const pairedMay = () => true;",
  "@/shared/lib/runtime-env": "export const getRuntimeEnv = () => ({ apiUrl: '' }); export const isLocalMode = () => true;",
  "@/shared/lib/messages": "export const msg = (key) => key; export const formatMsg = msg;",
  "@/shared/lib/api": `
    export const apiUrl = (p) => p;
    export const hostedRunsAvailable = () => false;
    export const webPicked = () => false;
    export const fetchWithAuthRetry = async (path, init = {}) => {
      const method = init.method ?? "GET";
      world.calls.push({ method, path, body: init.body && JSON.parse(init.body) });
      const answer = world.server.get(method + " " + path) ?? { status: 404 };
      return new Response(JSON.stringify(answer.body ?? {}), { status: answer.status ?? 200 });
    };`,
  "@/shared/lib/api-route":
    "export const sourceKey = (s, id) => id; export const parseSourceKey = (k) => ({ source: 'local', id: k });",
  "@/features/local-engine": `export { EngineError, engineCall } from "./client";
    export const forkEngineChat = async (input) => { world.engine.push(["fork", input]); return world.answers.get("fork")(input); };`,
  "./chat-media": "export const keepMedia = (media, read) => { world.files.set(media.id, read); };",
  "./active": `
    let ids = new Set();
    export const isEngineChat = (id) => ids.has(id);
    export const watchEngineChats = (cb, onEnd) => {
      if (!world.watched) { world.watched = true; world.end = () => onEnd?.(); world.push = (chats) => { ids = new Set(chats.map((c) => c.id)); cb(chats); }; }
      return () => {};
    };`,
  "./client": `
    export class EngineError extends Error { constructor(code, message, reason) { super(message); this.code = code; this.reason = reason; } }
    export const engineCall = async (group, method, ...args) => {
      world.engine.push([group + "." + method, ...args]);
      const answer = world.answers.get(group + "." + method);
      return answer ? answer(...args) : group === "media" ? [] : undefined;
    };
    export const engineStatus = async () => ({});
    export const forkEngineChat = async () => undefined;`,
};
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (stubs[specifier]) {
      return { shortCircuit: true, url: `data:text/javascript,${encodeURIComponent(stubs[specifier].replace(/"\.\/client"/, `"data:text/javascript,${encodeURIComponent(stubs["./client"] ?? "")}"`))}` };
    }
    const target = specifier.startsWith("@/")
      ? new URL(`../../../${specifier.slice(2)}`, import.meta.url)
      : specifier.startsWith(".") && context.parentURL?.startsWith("file:")
        ? new URL(specifier, context.parentURL)
        : null;
    if (target && !/\.tsx?$/.test(target.pathname)) {
      const file = [".ts", "/index.ts"].map((end) => new URL(target.href + end)).find((url) => existsSync(url));
      if (file) return nextResolve(file.href, context);
    }
    return nextResolve(specifier, context);
  },
});

const api = await import("./conversation-api.ts");
const { EngineError } = (await import(`data:text/javascript,${encodeURIComponent(stubs["./client"] ?? "")}`)) as {
  EngineError: new (code: string, message: string, reason?: string) => Error;
};

const day = (n: number) => `2026-12-${String(n).padStart(2, "0")}T00:00:00.000Z`;
const chat = (id: string, more: Json = {}) => ({
  id, folder: "/repo", title: `T ${id}`, status: "idle", interactionMode: "default", branch: null, worktreePath: null,
  archived: false, pinned: false, needsAnswer: false, done: false, wakesAt: null, group: null, tags: [], createdAt: day(1), updatedAt: day(5), ...more,
});
const row = (id: string, more: Json = {}) => ({
  id, title: `Row ${id}`, pinned: false, archived_at: null, created_at: day(1), updated_at: day(4), ...more,
});
const user = (id: string, turnId: string) => ({ id, turnId, role: "user", createdAt: day(5), frames: [], text: id });
const reply = (turnId: string, frames: unknown[]) => ({ id: `a-${turnId}`, turnId, role: "assistant", createdAt: day(5), frames, text: "" });
const say = (chunk: string, more: Json = {}) => ({ event: "message_patch", data: { chunk, ...more } });
const point = (turnNumber: number, turnId: string | null) => ({ id: `cp${turnNumber}`, scopeId: "s", turnId, turnNumber, ready: true, files: [] });
const snapshot = (id: string, more: Json = {}) => ({
  chat: chat(id),
  messages: [user("u1", "t1"), reply("t1", [say("one")]), user("u2", "t2"), reply("t2", [say("two")]), user("u3", "t3"), reply("t3", [say("three")])],
  activeTurnId: null, queued: [], checkpoints: [point(0, null), point(1, "t1"), point(2, "t2"), point(3, "t3")], hasEarlier: false, ...more,
});
const engineCalls = (name: string) => world.engine.filter(([each]) => each === name).map(([, ...args]) => args);
const LIST = "GET /agent/conversations";
const names = async (params = {}) => (await api.listConversations(params))?.map((each) => each.id);

let turn = 0;
beforeEach(async () => {
  world.server = new Map();
  world.answers.clear();
  // Each test has its own ids, because the module keeps its lists for the life of the window.
  turn += 1;
  await api.listConversations({ q: `start ${turn}` }, new AbortController().signal);
  world.push([]);
  world.calls = [];
  world.engine = [];
});

function listAnswers(rows: unknown[]) {
  const real = world.server.get.bind(world.server);
  world.server.get = (key: string) => (key.startsWith(LIST) && !key.startsWith(`${LIST}/`) ? { body: rows } : real(key));
}

test("the list holds each chat once, in one order, and the engine gives title, pin and state", async () => {
  listAnswers([row("both", { updated_at: day(9), last_seen_at: day(5) }), row("web", { updated_at: day(6) })]);
  world.push([chat("both", { status: "running" }), chat("new", { updatedAt: day(8) }), chat("pin", { pinned: true, updatedAt: day(2) })]);
  const list = await api.listConversations();
  assert.deepEqual(list?.map((each) => each.id), ["pin", "new", "web", "both"]);
  const both = list?.find((each) => each.id === "both");
  assert.equal(both?.title, "T both");
  assert.equal(both?.activity, "working");
  assert.equal(both?.lastSeenAt, day(5));
  assert.equal(list?.find((each) => each.id === "new")?.lastSeenAt, day(8));
  assert.equal(world.calls.filter((call) => call.path === "/local/cli-sessions/links").length, 1);
});

test("a chat keeps its issues, accounts, running terminals and subagents from the engine, and an older engine has none", async () => {
  listAnswers([row("web")]);
  const issues = [{ key: "ENG-7", title: "Slow start" }];
  world.push([chat("old"), chat("facts", { issues, runningTerminals: 2, runningSubagents: 3, earlierAccounts: ["claudeAgent"], model: { account: "codex", model: "m" } })]);
  const list = await api.listConversations();
  const facts = (id: string) => {
    const found = list?.find((each) => each.id === id);
    return [found?.issues, found?.runningTerminals, found?.account, found?.runningSubagents, found?.earlierAccounts];
  };
  assert.deepEqual(facts("facts"), [issues, 2, "codex", 3, ["claudeAgent"]]);
  assert.deepEqual(facts("old"), [undefined, undefined, undefined, undefined, undefined]);
  assert.deepEqual(facts("web"), [undefined, undefined, undefined, undefined, undefined]);
});

test("a later page gets no chats of the first page, and the same engine list asks for no new read", async () => {
  listAnswers([row("web")]);
  world.push([chat("e1")]);
  assert.deepEqual(await names({ offset: 50 }), ["web"]);
  const before = world.events;
  world.push([chat("e1")]);
  assert.equal(world.events, before);
  world.push([chat("e1", { title: "New" })]);
  assert.equal(world.events, before + 1);
});

test("a search shows the engine chats that match, with the text around the match", async () => {
  listAnswers([]);
  world.push([chat("hit"), chat("title", { title: "Find me" }), chat("other")]);
  world.answers.set("threads.search", () => [{ chatId: "hit", snippet: "...find..." }]);
  const list = await api.listConversations({ q: "find" });
  assert.deepEqual(list?.map((each) => [each.id, each.preview]).sort(), [["hit", "...find..."], ["title", null]]);
});

test("a side chat is in no list and no search, also when the server has a row for it", async () => {
  listAnswers([row("side"), row("main")]);
  world.push([chat("main"), chat("side", { title: "find me", sideChat: true })]);
  assert.deepEqual(await names(), ["main"]);
  world.answers.set("threads.search", () => [{ chatId: "side", snippet: "...find..." }]);
  listAnswers([]);
  assert.deepEqual(await names({ q: "find" }), []);
});

test("a chat shows its goal, and work that a turn left running, with its end", async () => {
  const start = (id: string, kind: string) => ({ event: "tool_start", data: { id, tool: kind, reason: "", arguments: {}, kind } });
  const left = (id: string, stoppable: boolean) => ({ event: "tool_end", data: { id, tool: "x", status: "ok", result: null, background: true, stoppable } });
  world.push([chat("b1")]);
  world.answers.set("threads.get", () => snapshot("b1", {
    goal: { objective: "Ship it", status: "active" },
    messages: [user("u1", "t1"), { ...user("async-answer:1", "t1"), text: "form" }, reply("t1", [
      start("c1", "command"), left("c1", false), start("s1", "subagent"), left("s1", true), start("c2", "command"), left("c2", false),
      { event: "background_end", data: { id: "c1", backgroundEnd: "completed", backgroundExitCode: 0, backgroundOutput: "ok" } },
      { event: "background_end", data: { id: "s1", backgroundEnd: "completed", backgroundReport: "All good" } },
    ])],
  }));
  const { detail } = await api.loadConversation("b1");
  assert.deepEqual(detail?.goal, { objective: "Ship it", status: "active" });
  assert.deepEqual(detail?.messages.map((each) => each.role), ["user", "assistant"]);
  const [command, agent, open] = detail?.messages[1]?.toolCalls ?? [];
  assert.equal(command?.payload?.backgroundOutput, "ok");
  assert.equal(command?.payload?.stoppable, false);
  assert.equal(agent?.payload?.backgroundEnd, "completed");
  assert.equal((agent?.payload?.transcript as Json[]).at(-1)?.text, "All good");
  assert.equal(open?.payload?.background, true);
  assert.equal(open?.payload?.backgroundEnd, undefined);
});

test("rename and archive change the engine first, and work without a server row", async () => {
  world.push([chat("r1")]);
  assert.equal((await api.patchConversation("r1", { title: "Mine" }))?.title, "Mine");
  assert.deepEqual(engineCalls("threads.rename"), [["r1", "Mine"]]);
  assert.equal(api.isArchivedChat({ archivedAt: (await api.setConversationArchived("r1", true)) ?? null, updatedAt: day(5) }), true);
  assert.equal(await api.setConversationArchived("r1", false), null);
  world.answers.set("threads.setPinned", () => {
    throw new EngineError("disconnected", "x");
  });
  assert.equal(await api.patchConversation("r1", { pinned: true }), null);
});

test("the engine holds the read mark of its chats, and the mark of Skynet's row does not count then", async () => {
  listAnswers([row("m1", { last_seen_at: day(9) }), row("m2", { last_seen_at: null }), row("m3", { last_seen_at: day(3) })]);
  world.push([chat("m1", { unread: true }), chat("m2", { unread: false }), chat("m3")]);
  const seen = async () => Object.fromEntries((await api.listConversations())!.map((each) => [each.id, each.lastSeenAt]));
  assert.deepEqual(await seen(), { m1: null, m2: day(5), m3: day(3) });
  assert.equal(await api.markConversationSeen("m1"), true);
  assert.equal(await api.markConversationUnseen("m2"), true);
  assert.deepEqual(engineCalls("threads.markRead"), [["m1"]]);
  assert.deepEqual(engineCalls("threads.markUnread"), [["m2"]]);
  assert.deepEqual(await seen(), { m1: day(5), m2: null, m3: day(3) });
  assert.equal(world.calls.some((call) => call.path.endsWith("/seen")), false);
});

test("an answer to a read mark that comes late does not hide a newer state of the chat", async () => {
  world.push([chat("l1", { unread: true })]);
  world.answers.set("threads.markRead", () => world.push([chat("l1", { unread: true, updatedAt: day(6) })]));
  await api.markConversationSeen("l1");
  listAnswers([row("l1")]);
  assert.equal((await api.listConversations())?.[0]?.lastSeenAt, null);
});

test("a mark that the engine refuses fails; with the engine off, and for a web chat, Skynet's server saves it", async () => {
  world.push([chat("o8", { unread: false })]);
  world.server.set("DELETE /agent/conversations/o8/seen", {});
  world.server.set("POST /agent/conversations/o8/seen", {});
  world.server.set("POST /agent/conversations/web8/seen", {});
  world.answers.set("threads.markUnread", () => {
    throw new EngineError("refused", "x");
  });
  assert.equal(await api.markConversationUnseen("o8"), false);
  assert.deepEqual(world.calls, []);
  world.answers.set("threads.markUnread", () => {
    throw new EngineError("disconnected", "x");
  });
  assert.equal(await api.markConversationUnseen("o8"), true);
  assert.equal(await api.markConversationSeen("web8"), true);
  assert.deepEqual(world.calls.map((call) => `${call.method} ${call.path}`), ["DELETE /agent/conversations/o8/seen", "POST /agent/conversations/web8/seen"]);
  listAnswers([row("o8", { last_seen_at: day(9) })]);
  world.push([chat("o8", { unread: true })]);
  world.end();
  assert.equal((await api.listConversations())?.[0]?.lastSeenAt, day(9));
});

test("a mark from while the engine was off shows at once, and goes to the engine when it is back", async () => {
  const later = () => new Promise((resolve) => setTimeout(resolve, 5));
  const off = () => {
    throw new EngineError("disconnected", "x", "off");
  };
  const seen = async () => Object.fromEntries((await api.listConversations())!.map((each) => [each.id, each.lastSeenAt]));
  listAnswers([row("w1", { last_seen_at: day(9) }), row("w2", { last_seen_at: null }), row("w3", { last_seen_at: null })]);
  const chats = [chat("w1", { unread: false }), chat("w2", { unread: true }), chat("w3", { unread: true })];
  world.push(chats);
  for (const [id, method] of [["w1", "DELETE"], ["w2", "POST"], ["w3", "POST"]]) world.server.set(`${method} /agent/conversations/${id}/seen`, {});
  world.answers.set("threads.markRead", off);
  world.answers.set("threads.markUnread", off);
  world.end();
  await api.markConversationUnseen("w1");
  await api.markConversationSeen("w2");
  await api.markConversationSeen("w3");
  listAnswers([row("w1", { last_seen_at: null }), row("w2", { last_seen_at: day(7) }), row("w3", { last_seen_at: day(7) })]);
  assert.deepEqual(await seen(), { w1: null, w2: day(7), w3: day(7) });
  assert.equal(engineCalls("threads.markRead").length, 2);

  // The engine is back. The user marks w3 again while the older marks are on their way.
  world.engine = [];
  world.answers.set("threads.markUnread", () => undefined);
  let arrive = () => {};
  world.answers.set("threads.markRead", () => new Promise<void>((resolve) => (arrive = resolve)));
  world.push(chats.map((each) => ({ ...each })));
  assert.equal((await seen()).w1, null);
  await later();
  assert.ok((await seen()).w2! > day(5));
  const again = api.markConversationUnseen("w3");
  arrive();
  await later();
  arrive();
  assert.equal(await again, true);
  await later();
  const marks = world.engine.filter(([name, id]) => String(name).startsWith("threads.mark") && String(id).startsWith("w")).map(([name, id, at]) => [name, id, typeof at]);
  assert.deepEqual(marks, [
    ["threads.markUnread", "w1", "undefined"],
    ["threads.markRead", "w2", "string"],
    ["threads.markRead", "w3", "string"],
    ["threads.markUnread", "w3", "undefined"],
  ]);
  assert.deepEqual(await seen(), { w1: null, w2: day(5), w3: null });
  assert.equal(world.stored.get("skynet.engine.read_marks"), "{}");
});

test("an old read mark goes to the engine one time, and never over a mark that the engine has", async () => {
  const rows = [row("c1", { last_seen_at: day(5) }), row("c2", { last_seen_at: null }), row("c3", { last_seen_at: day(2) }), row("c4", { last_seen_at: day(2) })];
  listAnswers(rows);
  world.push([chat("c1", { unread: null }), chat("c2", { unread: null }), chat("c3", { unread: true }), chat("c4", { unread: null })]);
  let fail = true;
  world.answers.set("threads.markRead", (id: string) => {
    if (id === "c4" && fail) throw new EngineError("disconnected", "x");
  });
  const list = await api.listConversations();
  assert.equal(list?.find((each) => each.id === "c1")?.lastSeenAt, day(5));
  await new Promise((resolve) => setTimeout(resolve));
  assert.deepEqual(engineCalls("threads.markRead"), [["c1", day(5)], ["c4", day(2)]]);
  assert.deepEqual(engineCalls("threads.markUnread"), [["c2"]]);
  // The one that failed goes again; the others do not.
  fail = false;
  world.engine = [];
  await api.listConversations();
  await new Promise((resolve) => setTimeout(resolve));
  assert.deepEqual(engineCalls("threads.markRead"), [["c4", day(2)]]);
  assert.deepEqual(engineCalls("threads.markUnread"), []);
});

test("an old read mark never goes over a mark that the user makes now", async () => {
  const settled = () => new Promise((resolve) => setTimeout(resolve));
  listAnswers([row("n1", { last_seen_at: null }), row("n2", { last_seen_at: null })]);
  // The user reads the chat, and a list comes before the engine has saved that.
  world.push([chat("n1", { unread: null })]);
  const read = Promise.withResolvers<void>();
  world.answers.set("threads.markRead", () => read.promise);
  const seen = api.markConversationSeen("n1");
  await api.listConversations();
  await settled();
  assert.deepEqual(engineCalls("threads.markUnread"), []);
  read.resolve();
  assert.equal(await seen, true);

  // The old mark is on its way already: the engine gets the user's mark after it.
  world.push([chat("n2", { unread: null })]);
  const copied = Promise.withResolvers<void>();
  world.answers.set("threads.markUnread", () => copied.promise);
  await api.listConversations();
  await settled();
  assert.deepEqual(engineCalls("threads.markUnread"), [["n2"]]);
  world.engine = [];
  const later = api.markConversationSeen("n2");
  await settled();
  assert.deepEqual(engineCalls("threads.markRead"), []);
  copied.resolve();
  assert.equal(await later, true);
  assert.deepEqual(engineCalls("threads.markRead"), [["n2"]]);

  // A mark that the engine did not save leaves the old one to go over.
  world.push([chat("n2", { unread: null }), chat("n3", { unread: null })]);
  listAnswers([row("n3", { last_seen_at: null })]);
  world.answers.set("threads.markRead", () => {
    throw new EngineError("refused", "x");
  });
  assert.equal(await api.markConversationSeen("n3"), false);
  world.engine = [];
  await api.listConversations();
  await settled();
  assert.deepEqual(engineCalls("threads.markUnread"), [["n3"]]);
});

test("a rename sends no read mark: it does not change what the engine counts as unread", async () => {
  world.push([chat("r2", { unread: false })]);
  world.server.set("PATCH /agent/conversations/r2", { body: row("r2", { last_seen_at: day(1) }) });
  assert.equal((await api.patchConversation("r2", { title: "Mine" }))?.lastSeenAt, day(5));
  assert.deepEqual(engineCalls("threads.markRead"), []);
});

test("a delete goes to the engine first; a failure there keeps the server's row", async () => {
  world.push([chat("d1"), chat("d2")]);
  assert.equal(await api.deleteConversation("d1"), true);
  world.calls = [];
  world.answers.set("threads.delete", () => {
    throw new EngineError("refused", "x");
  });
  assert.equal(await api.deleteConversation("d2"), false);
  assert.deepEqual(world.calls, []);
});

test("an old chat opens with its saved messages, the lost session, then the engine's messages", async () => {
  world.push([chat("o1")]);
  world.server.set("GET /agent/conversations/o1", {
    body: { ...row("o1"), messages: [{ role: "user", content: "old q" }, { role: "assistant", content: "old a" }] },
  });
  world.server.set("GET /local/cli-sessions/history/o1", { body: { resumed: false } });
  world.answers.set("threads.get", () => snapshot("o1", { hasEarlier: true, messages: [user("u3", "t3")] }));
  world.answers.set("threads.loadEarlier", () => snapshot("o1"));
  const detail = await api.getConversation("o1");
  assert.deepEqual(detail?.messages.map((each) => each.content), ["old q", "old a", "", "u1", "one", "u2", "two", "u3", "three"]);
  assert.equal(detail?.messages[2]?.notices?.[0]?.message, "local_engine.chat.session_lost");
});

test("an engine chat folds calls, thinking and steers, and leaves the running answer to the stream", async () => {
  world.push([chat("f1")]);
  world.answers.set("threads.get", () =>
    snapshot("f1", {
      activeTurnId: "t2",
      messages: [
        user("u1", "t1"),
        user("steer", "t1"),
        reply("t1", [
          { event: "reasoning_patch", data: { chunk: "hmm" } },
          say("Looking.", { phase: "commentary" }),
          { event: "tool_start", data: { id: "c1", tool: "Bash", reason: "", arguments: { command: "ls" }, kind: "command" } },
          { event: "tool_end", data: { id: "c1", tool: "Bash", status: "error", result: "no", exit_code: 2 } },
          say("Dome", { phase: "final" }),
          say("ne", { phase: "final", replace: 2 }),
        ]),
        user("u2", "t2"),
        reply("t2", [say("half")]),
      ],
    }),
  );
  const messages = (await api.getConversation("f1"))?.messages ?? [];
  assert.deepEqual(messages.map((each) => [each.role, each.content]), [["user", "u1"], ["user", "steer"], ["assistant", "Done"], ["user", "u2"]]);
  const call = messages[2]?.toolCalls?.[0];
  assert.equal(call?.status, "error");
  assert.equal(call?.payload?.exitCode, 2);
  assert.ok(messages[2]?.thinkingSegments?.length);
});

test("a chat that is gone is missing; an engine that does not answer is not", async () => {
  world.push([chat("g1")]);
  world.answers.set("threads.get", () => {
    throw new EngineError("not_found", "x");
  });
  assert.deepEqual(await api.loadConversation("g1"), { detail: null, missing: true });
  world.answers.set("threads.get", () => {
    throw new EngineError("disconnected", "x");
  });
  assert.deepEqual(await api.loadConversation("g1"), { detail: null, missing: false });
});

const options = (more: Json = {}) => ({
  conversation: true, files: true, reason: null, reasonCode: null, otherEdits: [],
  changes: { files: [{ path: "a.ts", kind: "changed" }], total: 1, fingerprint: "fp" }, ...more,
});

test("before message N is the checkpoint of turn N-1, after the messages from before the engine", async () => {
  world.push([chat("w1")]);
  world.server.set("GET /agent/conversations/w1", { body: { ...row("w1"), messages: [{ role: "user", content: "old" }] } });
  world.answers.set("threads.get", () => snapshot("w1"));
  world.answers.set("checkpoints.rewindOptions", () => options());
  assert.deepEqual(await api.previewRewind("w1", 0), { error: "agent.rewind.unsupported" });
  await api.previewRewind("w1", 1);
  await api.previewRewind("w1", 3);
  assert.deepEqual(engineCalls("checkpoints.rewindOptions"), [["w1", "cp0"], ["w1", "cp2"]]);
});

test("a rewind sends the fingerprint, and deletes other edits only when the plan named them", async () => {
  world.push([chat("w2")]);
  world.answers.set("threads.get", () => snapshot("w2"));
  const plan = async (more: Json = {}) => {
    world.answers.set("checkpoints.rewindOptions", () => options(more));
    const can = await api.previewRewind("w2", 1);
    assert.ok("plan" in can && can.plan);
    return can.plan;
  };
  assert.equal(await api.rewindConversation("w2", 1, true, await plan()), null);
  assert.equal(await api.rewindConversation("w2", 1, false, await plan({ otherEdits: ["b.ts"] })), null);
  assert.equal(await api.rewindConversation("w2", 1, true, await plan({ otherEdits: ["b.ts"] })), null);
  assert.deepEqual(engineCalls("checkpoints.rewind").map(([, input]) => input), [
    { checkpointId: "cp1", restoreFiles: true, fingerprint: "fp", discardOtherEdits: false },
    { checkpointId: "cp1", restoreFiles: false },
    { checkpointId: "cp1", restoreFiles: true, fingerprint: "fp", discardOtherEdits: true },
  ]);
  for (const [reason, outcome] of [
    ["changed_since_check", "look_again"], ["other_edits", "look_again"], ["unrestored", "files_left"],
    ["running", "agent.rewind.running"], ["in_use", "agent.rewind.failed"],
  ] as const) {
    world.answers.set("checkpoints.rewind", () => {
      throw new EngineError("refused", "x", reason);
    });
    assert.equal(await api.rewindConversation("w2", 1, true, await plan()), outcome);
  }
});

test("a message that joined a running turn is no place to rewind to or to fork before", async () => {
  world.push([chat("s1")]);
  world.answers.set("threads.get", () => snapshot("s1", { messages: [user("u1", "t1"), user("steer", "t1"), user("u2", "t2")] }));
  world.answers.set("checkpoints.rewindOptions", () => options());
  assert.deepEqual(await api.previewRewind("s1", 1), { error: "agent.rewind.unsupported" });
  assert.equal(await api.forkConversation("s1", 1), null);
  await api.previewRewind("s1", 2);
  assert.deepEqual(engineCalls("checkpoints.rewindOptions"), [["s1", "cp1"]]);
});

test("a fork ends after the turn of the kept message, in the place that the user chose", async () => {
  world.push([chat("k1")]);
  world.answers.set("threads.get", () => snapshot("k1"));
  world.answers.set("fork", (({ newChatId }: { newChatId: string }) => chat(newChatId)) as never);
  assert.equal(await api.forkConversation("k1", 2, async () => null), undefined);
  assert.deepEqual(engineCalls("fork"), []);
  const forked = await api.forkConversation("k1", 2, async () => ({ type: "new-worktree", baseRef: "main" }));
  await api.forkConversation("k1", api.EVERY_USER_TURN);
  const [first, all] = engineCalls("fork").map(([input]) => input as Json);
  assert.deepEqual(first, { chatId: "k1", newChatId: forked?.id, afterTurnId: "t2", workspace: { type: "new-worktree", baseRef: "main" } });
  assert.equal(all?.afterTurnId, undefined);
});

test("a fork of an old chat copies its saved messages under the same id, and leaves no half fork", async () => {
  world.push([chat("k2")]);
  world.server.set("GET /agent/conversations/k2", { body: { ...row("k2"), messages: [{ role: "user", content: "old" }] } });
  world.server.set("POST /agent/conversations/k2/fork", { body: row("copy") });
  world.answers.set("threads.get", () => snapshot("k2"));
  world.answers.set("fork", (({ newChatId }: { newChatId: string }) => chat(newChatId)) as never);
  assert.equal((await api.forkConversation("k2", 2))?.id, "copy");
  assert.equal((engineCalls("fork")[0]?.[0] as Json).afterTurnId, "t1");
  world.answers.set("fork", () => {
    throw new EngineError("refused", "x");
  });
  assert.equal(await api.forkConversation("k2", 2), null);
  assert.ok(world.calls.some((call) => call.method === "DELETE" && call.path.endsWith("/copy")));
});

test("a chat that ran when the engine went off or failed does not run for ever in the list", async () => {
  listAnswers([]);
  world.push([chat("run", { status: "running", runningTerminals: 1, runningSubagents: 1 }), chat("ask", { needsAnswer: true })]);
  const activity = async () => (await api.listConversations())?.map((each) => [each.id, each.activity]).sort();
  assert.deepEqual(await activity(), [["ask", "waiting"], ["run", "working"]]);
  const before = world.events;
  world.end();
  world.end();
  assert.equal(world.events, before + 1);
  assert.deepEqual(await activity(), [["ask", "idle"], ["run", "idle"]]);
  const ended = (await api.listConversations())?.find((each) => each.id === "run");
  assert.deepEqual([ended?.runningTerminals, ended?.runningSubagents], [undefined, undefined]);
  world.push([chat("run", { status: "running" }), chat("ask", { needsAnswer: true })]);
  assert.equal(world.events, before + 2);
  assert.deepEqual(await activity(), [["ask", "waiting"], ["run", "working"]]);
});

test("a turn that the engine's restart cut shows one line, also without an answer", async () => {
  const notice = (kind: string, message: string) => ({ event: "provider_notice", data: { level: "info", kind, message } });
  const end = { event: "turn_end", data: {} };
  world.push([chat("cut")]);
  world.answers.set("threads.get", () => snapshot("cut", {
    messages: [user("u1", "t1"), reply("t1", [notice("notice", "Cancelled because the server shut down before the provider work completed."), end]),
      reply("t2", [notice("notification", "T3 Code restarted and resumed this turn"), say("late"), { event: "done", data: {} }, end])],
  }));
  const { detail } = await api.loadConversation("cut");
  assert.deepEqual(detail?.messages.map((each) => [each.role, each.content, each.notices?.map((n) => n.message)]), [
    ["user", "u1", undefined],
    ["assistant", "", ["Cancelled because the server shut down before the provider work completed."]],
    ["assistant", "late", ["T3 Code restarted and resumed this turn"]],
  ]);
});

test("a background update keeps its mark, so the transcript can fold it", async () => {
  world.push([chat("wakes")]);
  const note = { event: "provider_notice", data: { level: "info", kind: "notification", message: "Checks passed", wake: true } };
  world.answers.set("threads.get", () => snapshot("wakes", {
    messages: [user("u1", "t1"), reply("t1", [say("Launched"), { event: "turn_end", data: {} }]), reply("t2", [note, say("Merged"), { event: "turn_end", data: {} }])],
  }));
  const { detail } = await api.loadConversation("wakes");
  assert.deepEqual(detail?.messages.map((each) => each.notices?.[0]?.wake), [undefined, undefined, true]);
});

test("the engine writes a new title, and the list and the server's row follow it", async () => {
  world.push([chat("retitle")]);
  world.answers.set("threads.regenerateTitle", () => "A better title");
  assert.equal(await api.regenerateConversationTitle("retitle"), "A better title");
  assert.deepEqual(engineCalls("threads.regenerateTitle"), [["retitle"]]);
  // The engine saved the title itself, so a rename would only repeat it.
  assert.deepEqual(engineCalls("threads.rename"), []);
  assert.deepEqual(world.calls, [
    { method: "PATCH", path: "/agent/conversations/retitle", body: { title: "A better title" } },
  ]);
  listAnswers([]);
  assert.equal((await api.listConversations())?.[0]?.title, "A better title");
});

test("a title that the engine cannot write changes nothing", async () => {
  world.push([chat("no-title")]);
  world.answers.set("threads.regenerateTitle", () => {
    throw new EngineError("refused", "no title");
  });
  assert.equal(await api.regenerateConversationTitle("no-title"), null);
  assert.deepEqual(world.calls, []);
});

test("a reload shows each request of the agent in its last state", async () => {
  const request = { id: "r1", chat_id: "c-ask", kind: "secret", status: "pending", answerable: true, label: "Key" };
  const saved = { ...request, status: "saved", answerable: false };
  const frames = [request, saved].map((data) => ({ event: "agent_request", data }));
  world.answers.set("threads.get", () => snapshot("c-ask", { messages: [user("u1", "t1"), reply("t1", frames)] }));
  world.push([chat("c-ask")]);
  const detail = await api.getConversation("c-ask");
  assert.deepEqual(detail?.messages.at(-1)?.requests, [saved]);
});

void test("a chat that left its project has no project, also when the server's row still names one", async () => {
  listAnswers([row("n1", { workspace: { provider: "local", repo_full_name: null, repo_path: "/work/app", env_mode: "local" } })]);
  world.push([chat("n1", { folder: "/work/scratch/n1", noProject: true })]);
  const listed = (await api.listConversations()).find(({ id }) => id === "n1");
  assert.ok(listed);
  assert.equal(listed.workspace, null);
});
