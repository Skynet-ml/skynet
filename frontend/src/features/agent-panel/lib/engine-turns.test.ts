/**
 * The turns of engine chats through the chat's real request, reader and handlers. The engine, Skynet's server and the
 * account list are fakes; the frames come from the engine's own recordings.
 */
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { beforeEach, test } from "node:test";

// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Any = any;
type Data = Record<string, unknown>;

const world = {
  calls: [] as unknown[][],
  sent: [] as Any[],
  gates: [] as Any[],
  streams: new Map<string, Any>(),
  answers: new Map<string, (...args: Any[]) => unknown>(),
  known: new Set<string>(),
  resumed: null as boolean | null,
  decides: (_chat: string, _call: Any): boolean => false,
  hosted: [] as string[],
};
Object.assign(globalThis, { world });

const features = new URL("../../", import.meta.url).href;
const data = (code: string) => `data:text/javascript,${encodeURIComponent(code)}`;
const client = data(`
  export class EngineError extends Error { constructor(code, message, reason) { super(message); this.code = code; this.reason = reason; } }
  export const engineCall = async (group, method, ...args) => {
    world.calls.push([group + "." + method, ...args]);
    return world.answers.get(group + "." + method)?.(...args);
  };
  export const engineWatch = (group, method, [chatId], update) => {
    world.streams.set(chatId, update);
    return () => world.streams.delete(chatId);
  };
  export const startEngineTurn = async (input) => { world.sent.push(input); await world.answers.get("turns.start")?.(input); return input.chatId; };
  export const engineStatus = async () => ({ state: "ready" });
  export const usesEngine = () => true;
  export const isEngineChat = (id) => world.known.has(id);
  export const watchEngineChats = () => () => {};`);
const stubs: Record<string, string> = {
  "@/shared/lib/paired-may": data("export const pairedMay = () => true;"),
  "@/shared/lib/runtime-env": data("export const getRuntimeEnv = () => ({ apiUrl: '' }); export const isLocalMode = () => true;"),
  "@/shared/lib/messages": data("export const msg = (key) => key; export const formatMsg = (key, params) => key + JSON.stringify(params ?? {});"),
  "@/shared/lib/api": data(`
    export const apiUrl = (path) => path;
    export const fetchWithAuthRetry = async (path, init = {}) => {
      if (!path.endsWith("/tool-gate")) { world.hosted.push(path); return new Response("{}"); }
      const chat = path.split("/").at(-2), call = JSON.parse(init.body);
      world.gates.push({ chat, ...call });
      return new Response(JSON.stringify({ decides: world.decides(chat, call) }));
    };`),
  "@/features/local-engine": client,
  "@/features/local-engine/chats": data(`
    export const isKnownEngineChat = (id) => world.known.has(id);
    export const engineChatResumed = async () => world.resumed;`),
  "@/features/local-engine/files": data(`export { toEngineWorkspace } from "${features}local-engine/lib/workspace.ts";`),
  "@/features/local-runtime": data(`
    export { engineModelChoice } from "${features}local-runtime/lib/engine-models.ts";
    export { engineAccountId } from "${features}local-runtime/lib/engine-accounts.ts";
    export { hostCliProvider, isHostCliModelId } from "${features}local-runtime/lib/local-models.ts";
    export const turnAccount = (accounts) => accounts;
    export const loadAccounts = async () => ({ data: "first" });`),
  "./chat-media": data(`
    export const knownMedia = (id) => ({ id, name: id + ".png", kind: "image" });
    export const keepMedia = (media, read) => { world.kept = { ...world.kept, [media.id]: { media, read } }; };
    export const fetchChatMedia = async (id) => new Blob([id], { type: "image/png" });`),
};
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (stubs[specifier]) return { shortCircuit: true, url: stubs[specifier] };
    const target = specifier.startsWith("@/")
      ? new URL(`../../../${specifier.slice(2)}`, import.meta.url)
      : specifier.startsWith(".") && context.parentURL?.startsWith("file:")
        ? new URL(specifier, context.parentURL)
        : null;
    if (target && !/\.(tsx?|json)$/.test(target.pathname)) {
      const file = [".ts", ".tsx", "/index.ts"].map((end) => new URL(target.href + end)).find((url) => existsSync(url));
      if (file) return nextResolve(file.href, context);
    }
    return nextResolve(specifier, context);
  },
});

const seam = await import("./engine-turns.ts");
const { EngineError } = (await import(client)) as Any;
const { engineTurn } = await import("./engine-turn-input.ts");
const { engineMedia } = await import("./engine-media.ts");
const { windowFiles } = await import("./window-files.ts");
const real = JSON.parse(
  readFileSync(new URL("../../local-engine/lib/turn-stream.fixtures.json", import.meta.url), "utf8"),
) as Record<string, Any[]>;

const tick = (ms = 0) => new Promise((resolve) => setTimeout(resolve, ms));
const SERVER = "skynet-0123456789abcdef";
const T = "turn-1";
const chatOf = (id: string, status = "running") => ({ ...real.approval![0].snapshot.chat, id, status });
const snapshot = (id: string, messageId: string, frames: Any[] = []) => ({
  chat: chatOf(id), activeTurnId: T, queued: [], hasEarlier: false, checkpoints: [], steer: true, steerFiles: true,
  messages: [
    { id: messageId, turnId: T, role: "user", text: "hi", frames: [] },
    { id: "reply", turnId: T, role: "assistant", text: "", frames },
  ],
});
const frame = (event: string, value: Data) => ({ type: "frame", turnId: T, sequence: 1, frame: { event, data: value } });
const question = (id: string, tool: string) =>
  frame("pending_approval", { id, tool, arguments: { a: 1 }, native: true, kind: "mcp_tool", options: ["once"] });

const request = (more: Data = {}): Any => ({
  user_message: "hi", chat_history: [], wizard_state: {}, trust_mode: "supervised", model: "codex-cli/gpt-test", steer_key: "m1", ...more,
});

/** Records the handlers that the chat gives to a turn. */
function screen(signal?: AbortSignal) {
  const seen: Array<[string, Any]> = [];
  const handlers = new Proxy({}, {
    get: (_, name) => (name === "signal" ? signal : (...args: unknown[]) => void seen.push([String(name), args.length > 1 ? args : args[0]])),
  }) as Any;
  return { handlers, seen, of: (name: string) => seen.filter(([each]) => each === name).map(([, value]) => value) };
}

/** Starts a turn whose stream already has the message. */
async function start(chatId: string, more: Data = {}) {
  world.known.add(chatId);
  const out = screen();
  const steerKey = String(more.steer_key ?? "m1");
  const done = seam.runEngineTurn(request({ conversation_id: chatId, ...more }), out.handlers);
  await tick(5);
  const push = async (...updates: Any[]) => {
    for (const update of updates) world.streams.get(chatId)?.(update);
    await tick(5);
  };
  await push({ type: "snapshot", snapshot: snapshot(chatId, steerKey) });
  const end = async () => {
    await push(frame("done", { result: "x", stop_reason: "stop" }), frame("turn_end", {}));
    await done;
  };
  return { ...out, push, end };
}
const calls = (name: string) => world.calls.filter(([each]) => each === name).map(([, ...args]) => args);

const CODEX_MODEL = {
  id: "gpt-test", name: "GPT", isDefault: true,
  options: [
    { id: "reasoningEffort", label: "Effort", type: "select", role: "reasoning", choices: [{ id: "low", label: "Low" }, { id: "high", label: "High" }] },
    { id: "serviceTier", label: "Speed", type: "select", choices: [{ id: "default", label: "Default" }, { id: "fast", label: "Fast" }] },
  ],
};
const clis = ["codex", "codex-a1"].map((account) => ({ account, installed: true, steer: true, planMode: true, models: [CODEX_MODEL] }));
const { SERVICE_TIER } = await import("../../../shared/lib/model-options.ts" as string);

beforeEach(() => {
  world.calls = [];
  world.sent = [];
  world.gates = [];
  world.hosted = [];
  world.streams.clear();
  world.known.clear();
  world.resumed = null;
  world.decides = () => false;
  world.answers = new Map<string, (...args: Any[]) => unknown>([
    ["models.listClis", () => clis],
    ["providers.list", () => []],
    ["threads.get", (id: string) => snapshot(id, "m1")],
  ]);
});

test("a gated Skynet tool gives no card of the CLI and one answer for this call only", async () => {
  world.decides = (chat, call) => chat === "c1" && call.tool === `mcp__${SERVER}__submit_job`;
  const turn = await start("c1");
  const card = question("a1", `mcp__${SERVER}__submit_job`);
  // A reconnect gives the open card again.
  await turn.push(card, card);
  assert.deepEqual(turn.of("onPendingApproval"), []);
  const answers = calls("approvals.answerApproval");
  assert.equal(answers.length, 1);
  assert.equal(answers[0]![0], "c1");
  assert.equal((answers[0]![1] as Data).decision, "accept");
  await turn.push(frame("approval_resolved", { id: "a1", tool: "x", approved: true }));
  assert.deepEqual(turn.of("onApprovalResolved"), []);
  await turn.end();
});

test("the files of an answer go to their question", async () => {
  const { push, end } = await start("c1");
  await push(frame("user_input_request", { request_id: "form", questions: [{ id: "a", question: "Which?" }] }));
  assert.equal(await seam.answerEngineQuestion("form", { a: [] }, { a: ["f1"] }), "sent");
  assert.deepEqual(calls("approvals.answerQuestion"), [
    ["c1", { requestId: "form", answers: {}, attachments: { a: [{ name: "f1.png", mimeType: "image/png", data: btoa("f1") }] } }],
  ]);
  await end();
});

test("the engine stores a file of the window in pieces before the answer", async () => {
  // Node has no FileReader. This fake reads the bytes as the browser does.
  Object.assign(globalThis, {
    FileReader: class {
      result = "";
      onload = () => {};
      readAsDataURL(blob: Blob) {
        void blob.arrayBuffer().then((bytes) => {
          this.result = `data:;base64,${Buffer.from(bytes).toString("base64")}`;
          this.onload();
        });
      }
    },
  });
  const MB = 1024 * 1024;
  const stored = { type: "file", id: "s1", name: "a.zip", mimeType: "application/zip", sizeBytes: 9 * MB };
  world.answers.set("movedChat.addFile", (_chat, piece) => (piece.offset ? stored : null));
  windowFiles.set("w1", new File([new Uint8Array(9 * MB)], "a.zip", { type: "application/zip" }));
  windowFiles.set("w2", new File(["dot"], "dot.png", { type: "image/png" }));
  const { push, end } = await start("c1");
  await push(frame("user_input_request", { request_id: "form", questions: [{ id: "a", question: "Which?" }] }));
  assert.equal(await seam.answerEngineQuestion("form", { a: [] }, { a: ["w1", "w2"] }), "sent");
  const pieces = calls("movedChat.addFile");
  assert.deepEqual(pieces.map(([chat, piece]) => [chat, (piece as Any).offset, (piece as Any).sizeBytes]), [["c1", 0, 9 * MB], ["c1", 8 * MB, 9 * MB]]);
  assert.deepEqual(calls("approvals.answerQuestion"), [
    ["c1", { requestId: "form", answers: {}, attachments: { a: [{ name: "dot.png", mimeType: "image/png", data: btoa("dot") }] }, uploads: { a: [stored] } }],
  ]);
  windowFiles.clear();
  await end();
});

test("a tool without a gate, a foreign server and a failed answer keep the CLI's card", async () => {
  const turn = await start("c1");
  await turn.push(question("a1", `mcp__${SERVER}__read_job`), question("a2", "mcp__skynet-x__submit_job"), question("a3", "mcp__github__push"));
  assert.deepEqual(turn.of("onPendingApproval").map((card) => card.id).sort(), ["a1", "a2", "a3"]);
  // The server judges the exact name. A tool with another prefix is not even asked about.
  assert.deepEqual(world.gates.map((gate) => gate.tool), [`mcp__${SERVER}__read_job`, "mcp__skynet-x__submit_job"]);
  assert.deepEqual(calls("approvals.answerApproval"), []);
  world.decides = () => true;
  world.answers.set("approvals.answerApproval", () => {
    throw new Error("gone");
  });
  await turn.push(question("a4", `mcp__${SERVER}__submit_job`));
  assert.ok(turn.of("onPendingApproval").some((card) => card.id === "a4"));
  await turn.end();
});

test("two chats do not mix their cards", async () => {
  world.decides = (chat) => chat === "c1";
  const one = await start("c1");
  const two = await start("c2", { steer_key: "m2" });
  await one.push(question("a1", `mcp__${SERVER}__submit_job`));
  await two.push(question("b1", `mcp__${SERVER}__submit_job`));
  assert.deepEqual(one.of("onPendingApproval"), []);
  assert.deepEqual(two.of("onPendingApproval").map((card) => card.id), ["b1"]);
  assert.deepEqual(calls("approvals.answerApproval").map(([chat]) => chat), ["c1"]);
  await one.end();
  await two.end();
});

test("each message reaches the engine with the picked account, effort and other options", async () => {
  const picks = { cli_account: "a1", reasoning_effort: "high", model_options: { [SERVICE_TIER]: "fast" } };
  const model = { account: "codex-a1", model: "gpt-test", options: { reasoningEffort: "high", serviceTier: "fast" } };
  const first = seam.runEngineTurn(request(picks), screen().handlers);
  await tick(5);
  void first;
  const next = await start("c1", { ...picks, steer_key: "m2" });
  // A queued message is a normal request after the running turn.
  await next.end();
  const queued = await start("c1", { ...picks, steer_key: "m3" });
  assert.deepEqual(world.sent.map((input) => input.model), [model, model, model]);
  // A steer goes into the running turn, so it repeats the choice of the chat.
  const channel = seam.engineSteerChannel("m3", {} as Any);
  assert.ok(await channel.post({ kind: "text", text: "also this" } as Any));
  assert.equal(world.sent.length, 4);
  assert.equal(world.sent[3].delivery, "steer");
  assert.deepEqual(world.sent[3].model, chatOf("c1").model);
  assert.deepEqual(calls("turns.setModel"), []);
  await queued.end();
});

test("a follow-up without a pick keeps the account of the chat, and the rest of the choice", async () => {
  world.answers.set("threads.get", (id: string) => ({
    ...snapshot(id, "m1"), chat: { ...chatOf(id), model: { account: "codex-a1", model: "gpt-test" } },
  }));
  const turn = await start("c1");
  assert.equal(world.sent[0].model.account, "codex-a1");
  await turn.end();
});

test("only the first turn has the workspace", async () => {
  const workspace = {
    repo_provider: "local", repo_path: "/repo", env_mode: "worktree", worktree_base: "develop", worktree_from_origin: false,
  };
  void seam.runEngineTurn(request({ workspace }), screen().handlers);
  await tick(5);
  const turn = await start("c1", { workspace, steer_key: "m2" });
  const [first, next] = world.sent;
  assert.equal(first.folder, "/repo");
  assert.match(first.workspace.type, /worktree/);
  assert.match(JSON.stringify(first.workspace), /develop/);
  assert.equal(next.folder, "");
  assert.equal("workspace" in next, false);
  await turn.end();
});

test("the first message of a new chat links the pull request that the user checked out", async () => {
  const workspace = { repo_provider: "local", repo_path: "/repo", env_mode: "local", pull_request: "https://github.com/acme/app/pull/7" };
  const send = async (more: Data = {}) => {
    world.calls = [];
    const out = screen();
    const done = seam.runEngineTurn(request({ workspace, ...more }), out.handlers);
    await tick(5);
    const chatId = world.sent.at(-1).chatId;
    const push = (update: Any) => world.streams.get(chatId)!(update);
    push({ type: "snapshot", snapshot: snapshot(chatId, "m1") });
    await tick(5);
    push(frame("done", { result: "", stop_reason: "stop" }));
    push(frame("turn_end", {}));
    await done;
    return { chatId, linked: calls("pullRequests.link"), notices: out.of("onProviderNotice") };
  };
  const first = await send();
  assert.deepEqual(first.linked, [[first.chatId, workspace.pull_request]]);
  assert.deepEqual(first.notices, []);
  // A chat that is open already keeps its own links.
  world.known.add("open");
  assert.deepEqual((await send({ conversation_id: "open" })).linked, []);
  world.answers.set("pullRequests.link", () => {
    throw new EngineError("failed", "raw");
  });
  assert.equal((await send()).notices[0].message, "agent.worktree.pull.link_failed");
});

test("each message takes the setup screen along, and a new chat its remote repository", async () => {
  const wizard_state = { wizard_screen: "artifact", repo_path: "/repo" };
  const workspace = { repo_provider: "github", repository: "acme/app", repo_branch: null };
  const message = { wizard_state, locale: "he", timezone: "Asia/Jerusalem", workspace };
  const { input } = await engineTurn(request(message));
  assert.deepEqual([input.wizardState, input.locale, input.timezone], [wizard_state, "he", "Asia/Jerusalem"]);
  assert.deepEqual(input.repository, workspace);
  world.known.add("open");
  const next = (await engineTurn(request({ ...message, conversation_id: "open" }))).input;
  assert.deepEqual(next.wizardState, wizard_state);
  assert.equal("repository" in next, false);
  const local = { repo_provider: "local", repo_path: "/repo", repository: null };
  assert.equal("repository" in (await engineTurn(request({ workspace: local }))).input, false);
});

test("only a chat that is new to the engine takes the MCP switches along", async () => {
  const mcp_servers = { docs: false };
  world.known.add("open");
  assert.deepEqual((await engineTurn(request({ mcp_servers }))).input.mcpServers, mcp_servers);
  assert.equal("mcpServers" in (await engineTurn(request({ conversation_id: "open", mcp_servers }))).input, false);
});

test("the lost session shows live, only for a chat that moves to the engine now", async () => {
  for (const [known, resumed, shows] of [[false, false, true], [false, true, false], [true, false, false]] as const) {
    world.resumed = resumed;
    world.known.clear();
    if (known) world.known.add("old");
    world.answers.set("threads.get", (id: string) => {
      if (known || world.sent.length) return snapshot(id, "m1");
      throw new EngineError("not_found", "");
    });
    world.sent = [];
    const out = screen();
    const done = seam.runEngineTurn(request({ conversation_id: "old" }), out.handlers);
    await tick(5);
    world.streams.get("old")!({ type: "snapshot", snapshot: snapshot("old", "m1") });
    await tick(5);
    const lost = out.seen.filter(([, value]) => JSON.stringify(value)?.includes("session_lost"));
    assert.equal(lost.length > 0, shows, JSON.stringify({ known, resumed }));
    world.streams.get("old")!(frame("done", { result: "", stop_reason: "stop" }));
    world.streams.get("old")!(frame("turn_end", {}));
    await done;
  }
});

test("an image larger than 2000 px goes smaller", async () => {
  const fakes = globalThis as Any;
  fakes.createImageBitmap = async () => ({ width: 4000, height: 3000, close() {} });
  fakes.OffscreenCanvas = class {
    getContext = () => ({ fillRect() {}, drawImage() {} });
    convertToBlob = async ({ type }: { type: string }) => new Blob(["small"], { type });
  };
  try {
    const turn = await start("c1", { media_ids: ["f1"] });
    assert.equal(world.sent[0].attachments[0].data, btoa("small"));
    await turn.end();
  } finally {
    Reflect.deleteProperty(fakes, "createImageBitmap");
    Reflect.deleteProperty(fakes, "OffscreenCanvas");
  }
});

test("files go with the message, and the files of a loaded chat open from the engine", async () => {
  const turn = await start("c1", { media_ids: ["f1"] });
  assert.deepEqual(world.sent[0].attachments, [{ name: "f1.png", mimeType: "image/png", data: btoa("f1") }]);
  await turn.end();
  const file = { id: "e1", name: "a.png", mimeType: "image/png", messageId: "m1" };
  world.answers.set("media.attachments", () => [file]);
  world.answers.set("media.readAttachment", () => ({ mimeType: "image/png", base64: btoa("pixels") }));
  const media = await engineMedia("c1");
  assert.deepEqual(media.get("m1"), [{ id: "e1", name: "a.png", kind: "image" }]);
  const blob = (await (world as Any).kept.e1.read()) as Blob;
  assert.equal(await blob.text(), "pixels");
  assert.equal(blob.type, "image/png");
  assert.deepEqual(calls("media.readAttachment"), [[{ id: "e1", name: "a.png", mimeType: "image/png" }]]);
});

test("an edit that the engine refuses gives plain text and sends nothing", async () => {
  world.known.add("c1");
  const old = snapshot("c1", "m0", [frame("done", { result: "x" }).frame]);
  world.answers.set("threads.get", () => old);
  world.answers.set("checkpoints.list", () => [{ id: "p0", turnId: null, turnNumber: 0 }]);
  for (const [reason, key] of [["t3_refused", "edit_refused"], ["running", "edit_running"]] as const) {
    world.answers.set("checkpoints.rewind", () => { throw new EngineError("refused", "ProviderThread technical", reason); });
    const out = screen();
    await seam.runEngineTurn(request({ conversation_id: "c1", edit_user_text: "hi", steer_key: "m2" }), out.handlers);
    assert.deepEqual(out.of("onError"), [[`local_engine.turn.${key}`, "refused"]]);
  }
  assert.equal(world.sent.length, 0);
});

test("the plan pick and the permission mode reach the engine", async () => {
  const turn = await start("c1", { interaction_mode: "plan", trust_mode: "full_access" });
  assert.equal(world.sent[0].interactionMode, "plan");
  assert.equal(world.sent[0].permissionMode, "full-access");
  await turn.end();
});

test("a turn that the engine moves off a full account names Skynet's account", async () => {
  world.known.add("c1");
  const out = screen();
  const run = seam.runEngineTurn(request({ conversation_id: "c1", cli_account: "a1" }), out.handlers);
  await tick(5);
  const moved = snapshot("c1", "m1");
  moved.chat.model = { account: "codex-a2", model: "gpt-test" };
  const push = world.streams.get("c1")!;
  push({ type: "snapshot", snapshot: moved });
  await tick(5);
  assert.deepEqual(out.of("onAccountSwitched"), [{ provider: "codex-cli", to: "a2" }]);
  push(frame("done", { stop_reason: "stop" }));
  push(frame("turn_end", {}));
  await run;
});

test("a chat goes on with another CLI in the same chat", async () => {
  const turn = await start("c1", { model: "claude-code/opus", cli_account: "work" });
  assert.equal(world.sent[0].chatId, "c1");
  assert.deepEqual(world.sent[0].model, { account: "claudeAgent-work", model: "opus" });
  await turn.end();
});

test("a command of the CLI goes as it is, and the output of a command arrives while it runs", async () => {
  const turn = await start("c1", { user_message: "/compact keep the names" });
  assert.equal(world.sent[0].text, "/compact keep the names");
  await turn.push(frame("tool_output", { id: "t1", chunk: "line 1\n" }));
  assert.deepEqual(turn.of("onToolOutput"), [{ id: "t1", chunk: "line 1\n", skipped: false }]);
  await turn.end();
});

test("a steer takes its files along, and a CLI that takes none makes the next files wait", async () => {
  const media = [{ id: "shot", name: "shot.png", kind: "image" }];
  const turn = await start("c1", { steer_key: "m9" });
  world.sent = [];
  const applied: Any[] = [];
  const channel = seam.engineSteerChannel("m9", { onApplied: (event: Any) => applied.push(event) } as Any, true);
  assert.equal(channel.files?.(), true);
  const id = await channel.post({ kind: "text", text: "see" } as Any, media as Any);
  assert.equal(world.sent[0].delivery, "steer");
  assert.deepEqual(world.sent[0].attachments.map((file: Any) => [file.name, file.mimeType]), [["shot.png", "image/png"]]);
  assert.deepEqual(applied.map((event) => [event.ids, event.media]), [[[id], media]]);

  world.answers.set("threads.get", (chat: string) => ({ ...snapshot(chat, "m9"), steerFiles: false }));
  assert.equal(await channel.post({ kind: "text", text: "more" } as Any, media as Any), null);
  assert.equal(world.sent.length, 1);
  assert.equal(channel.files?.(), false);
  await turn.end();
  assert.equal(seam.engineSteerChannel("m9", {} as Any).files, undefined, "a chat of the present path keeps its rule");
});

test("a follow-up goes to the queue of the engine with the pick of now, and a refusal keeps it here", async () => {
  const turn = await start("c1", { steer_key: "m1" });
  world.sent = [];
  let heard = 0;
  const off = seam.onEngineQueued(() => (heard += 1));
  const item = { id: "p1", text: "next", serverId: "m2" };
  let pick: Any = request({ conversation_id: "c1", user_message: "next", reasoning_effort: "high" });
  const channel = seam.engineSteerChannel("m1", {} as Any, true, async () => pick);
  assert.equal(await channel.queue!(item, () => true), true);
  assert.deepEqual(world.sent.map(({ chatId, messageId, text, delivery }) => [chatId, messageId, text, delivery]), [["c1", "m2", "next", "queue"]]);
  assert.equal(world.sent[0].model.options.reasoningEffort, "high");
  assert.equal(heard, 1);
  assert.equal(await channel.waits!(), true);

  world.answers.set("turns.start", () => { throw new EngineError("refused", "busy"); });
  assert.equal(await channel.queue!(item, () => true), false);
  world.answers.set("turns.start", () => { throw new EngineError("internal", "?"); });
  await assert.rejects(channel.queue!(item, () => true));
  pick = null;
  world.sent = [];
  assert.equal(await channel.queue!(item, () => true), false);
  assert.equal(world.sent.length, 0);
  assert.equal(heard, 1);
  off();
  assert.equal(seam.engineSteerChannel("m1", {} as Any, false, async () => pick).queue, undefined, "a cloud chat keeps its queue");
  await turn.end();
});

test("Stop waits for a follow-up on its way, so that it does not start a turn after the stop", async () => {
  const turn = await start("c1", { steer_key: "m1" });
  let arrive = () => {};
  world.answers.set("turns.start", () => new Promise<void>((resolve) => (arrive = resolve)));
  const channel = seam.engineSteerChannel("m1", {} as Any, true, async () => request({ conversation_id: "c1" }));
  const queued = channel.queue!({ id: "p1", text: "next", serverId: "m2" }, () => true);
  await tick(5);
  const stopped = seam.stopEngineTurn("m1");
  await tick(5);
  const stops = () => world.calls.filter(([name]) => /^turns\.(stop|interrupt)/.test(String(name))).length;
  assert.equal(stops(), 0);
  arrive();
  await Promise.all([queued, stopped]);
  assert.equal(stops(), 1);
  await turn.end();
});
