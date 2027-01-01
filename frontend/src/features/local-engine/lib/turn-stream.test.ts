/**
 * Runs the turn reader on updates that the real engine sent (`turn-stream.fixtures.json`, recorded with a fake CLI).
 * The plan, to-do, subagent and compaction frames come from the engine's own frame builder.
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { createEngineTurns, ownText, type EngineLink, type TurnSink } from "./turn-stream.ts";

type Data = Record<string, unknown>;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Update = any;
const real = JSON.parse(readFileSync(new URL("./turn-stream.fixtures.json", import.meta.url), "utf8")) as Record<string, Update[]>;

const tick = () => new Promise((resolve) => setTimeout(resolve));
const turnOf = (updates: Update[]): string => updates.find((each) => each.type === "frame").turnId;
const without = (updates: Update[], ...events: string[]) =>
  updates.filter((each) => each.type !== "frame" || !events.includes(each.frame.event));
const upTo = (updates: Update[], event: string) => updates.slice(0, updates.findIndex((each) => each.frame?.event === event) + 1);

/** An engine that answers from memory. `push` sends updates to the open streams of a chat. */
function engine(answers: Record<string, (...args: never[]) => unknown> = {}) {
  const calls: unknown[][] = [];
  const sent: Parameters<EngineLink["start"]>[0][] = [];
  const streams = new Map<string, Array<{ update: (update: Update) => void; error: (error: { code: string; message: string }) => void }>>();
  const link: EngineLink = {
    call: async (group, method, ...args) => {
      calls.push([`${group}.${method}`, ...args]);
      const answer = answers[`${group}.${method}`];
      return (answer ? answer(...(args as never[])) : undefined) as never;
    },
    watch: (chatId, update, error) => {
      const stream = { update, error };
      streams.set(chatId, [...(streams.get(chatId) ?? []), stream]);
      return () => streams.set(chatId, (streams.get(chatId) ?? []).filter((each) => each !== stream));
    },
    start: async (input) => {
      sent.push(input);
      return input.chatId;
    },
  };
  const push = async (chatId: string, updates: Update[]) => {
    for (const update of updates) {
      for (const stream of streams.get(chatId) ?? []) stream.update(update);
      await tick();
    }
  };
  const drop = (chatId: string) => streams.get(chatId)?.forEach((each) => each.error({ code: "disconnected", message: "" }));
  return { turns: createEngineTurns(link), link, calls, sent, push, drop, open: (chatId: string) => streams.get(chatId)?.length ?? 0 };
}

function reader(signal?: AbortSignal) {
  const events: Array<[string, Data]> = [];
  const add = (event: string, data: Data = {}) => void events.push([event, data]);
  const sink: TurnSink = {
    signal,
    onEvent: add,
    onFollow: () => add("FOLLOW"),
    onReplay: (old) => add("REPLAY", { old }),
    onReconnect: (progress) => add("RECONNECT", { attempt: progress?.attempt ?? null }),
    onGone: (chatId, hadEvents) => add("GONE", { chatId, hadEvents }),
    onError: (message, code) => add("ERROR", { message, code }),
  };
  return {
    sink,
    events,
    names: () => events.map(([event]) => event),
    all: (event: string) => events.filter(([each]) => each === event).map(([, data]) => data),
    text: () =>
      events
        .filter(([event, { parent_id }]) => event === "message_patch" && !parent_id)
        .reduce((text, [, { chunk, replace }]) => (replace ? text.slice(0, -Number(replace)) : text) + String(chunk), ""),
  };
}

const input = (chatId: string, messageId: string, more: Data = {}) =>
  ({ chatId, messageId, text: "hi", title: "hi", folder: "/project", model: { account: "turns_a", model: "default" }, permissionMode: "approval-required", ...more }) as never;

/** The answer of a chat that has the message of a turn. The recorded streams opened before the message came. */
const withMessage = (updates: Update[], id: string, more: Data = {}) => ({
  chat: updates[0].snapshot.chat, messages: [{ id, turnId: turnOf(updates), role: "user", text: "hi", frames: [] }], ...more,
});

/** Runs one recorded turn in a fresh engine. */
async function play(updates: Update[], chatId: string, messageId: string, more: Data = {}, answers: Parameters<typeof engine>[0] = {}) {
  const world = engine(answers);
  const out = reader();
  const done = world.turns.run("key", input(chatId, messageId, more), out.sink);
  await tick();
  await world.push(chatId, updates);
  return { ...world, ...out, done };
}

/** A turn of the engine's stream that holds these frames. */
const turn = (frames: unknown[]) => [
  real.approval[0],
  ...[...frames, { event: "done", data: {} }, { event: "turn_end", data: {} }].map((frame) => ({ type: "frame", turnId: turnOf(real.approval), sequence: 1, frame })),
];

test("a turn gives its events in order, and its end closes the stream", async () => {
  const { names, text, all, done, open, turns, sent } = await play(real.approval, "c1", "m1");
  await done;
  assert.deepEqual(names(), [
    "conversation_meta", "message_patch", "tool_start", "pending_approval", "approval_resolved", "tool_end", "message_patch", "done", "turn_end",
  ]);
  assert.deepEqual(all("conversation_meta"), [{ conversation_id: "c1", turn_id: "run:thread:c1:ordinal:1", title: "c1", updated_at: real.approval[0].snapshot.chat.updatedAt }]);
  assert.equal(all("done")[0].assistant_message, text());
  assert.equal(sent.length, 1);
  assert.equal(open("c1"), 0);
  assert.equal(turns.has("key"), false);
});

test("a reload in mid-turn shows the turn until now, and then the rest one time", async () => {
  const first = await play(real.approval, "c1", "m1");
  const { turns, push } = engine();
  const out = reader();
  const joined = turns.join("tab2", "c1", turnOf(real.approval), out.sink);
  await push("c1", real.reload);
  assert.deepEqual(out.names(), ["FOLLOW", "REPLAY", "message_patch", "tool_start", "pending_approval", "REPLAY"]);
  assert.deepEqual(out.all("REPLAY"), [{ old: true }, { old: false }]);
  await push("c1", real.approval.slice(6));
  await joined;
  assert.equal(out.text(), first.text());
  for (const event of ["tool_start", "tool_end", "approval_resolved", "done"]) assert.equal(out.all(event).length, 1, event);
});

test("a join to a turn that ended says so and shows nothing", async () => {
  const { turns, push } = engine();
  const out = reader();
  const joined = turns.join("tab2", "c1", "run:thread:c1:ordinal:9", out.sink);
  await push("c1", real.reload);
  await joined;
  assert.deepEqual(out.names(), ["GONE"]);
});

test("a lost stream comes back without a second copy of anything", async () => {
  const { turns, push, drop } = engine();
  const out = reader();
  const done = turns.run("key", input("c5", "m5"), out.sink);
  await tick();
  const [start, ...rest] = real.lost;
  await push("c5", [start]);
  for (const update of rest) {
    if (update.type === "snapshot") drop("c5");
    await push("c5", [update]);
  }
  const last = real.lost.findLast((each) => each.type === "snapshot").snapshot;
  const answer = last.messages.find((each: Update) => each.role === "assistant");
  assert.ok(out.all("RECONNECT").some(({ attempt }) => attempt === 1) && out.all("RECONNECT").some(({ attempt }) => attempt === null));
  assert.equal(out.text(), answer.text);
  assert.equal(out.all("tool_start").length, 1);
  if (answer.frames.some((each: Update) => each.event === "turn_end")) await done;
});

test("a stream that stays lost ends with a connection error, and the turn can still be stopped", async () => {
  const { turns, drop, calls } = engine();
  const out = reader();
  const done = turns.run("key", input("c5", "m5"), out.sink);
  await tick();
  for (let attempt = 0; attempt < 21; attempt += 1) drop("c5");
  await done;
  assert.equal(out.all("ERROR")[0].code, "connection_lost");
  await turns.stop("key");
  assert.deepEqual(calls, [["turns.stop", "c5"]]);
});

test("a stopped turn ends without `done`, and says that nobody finished it", async () => {
  const { names, turns, done, all } = await play(real.stop, "stopped", "m1", {}, { "threads.get": () => withMessage(real.stop, "m1") });
  await done;
  assert.deepEqual(names().slice(-3), ["provider_notice", "turn_end", "GONE"]);
  assert.equal(all("provider_notice")[0].kind, "interrupted");
  assert.equal(turns.has("key"), false);
});

test("a stop before the engine has the message waits for it", async () => {
  const { turns, link, calls } = engine();
  let arrive = () => {};
  link.start = () => new Promise((resolve) => (arrive = () => resolve("c3")));
  const leave = new AbortController();
  const done = turns.run("key", input("c3", "m3"), reader(leave.signal).sink);
  leave.abort();
  const stopped = turns.stop("key");
  await tick();
  assert.deepEqual(calls, []);
  arrive();
  await Promise.all([done, stopped]);
  assert.deepEqual(calls, [["turns.stop", "c3"]]);
});

test("two open chats do not mix, also when each stream carries both turns", async () => {
  const { turns, push } = engine();
  const [left, right] = [reader(), reader()];
  const done = [turns.run("a", input("c6", "m6"), left.sink), turns.run("b", input("c7", "m7"), right.sink)];
  await tick();
  for (let at = 0; at < real.left.length; at += 1) {
    await push("c6", real.left.slice(at, at + 1));
    await push("c7", real.right.slice(at, at + 1));
  }
  await Promise.all(done);
  assert.equal(left.text(), "L1\nL2\n");
  assert.equal(right.text(), "R1\nR2\n");
  const mixed = [real.left[0], ...real.right.filter((each) => each.type === "frame"), ...real.left.filter((each) => each.type === "frame")];
  const alone = await play(mixed, "c6", "m6");
  assert.equal(alone.text(), "L1\nL2\n");
});

test("an answer to an approval carries its choice to the right chat", async () => {
  const { turns, calls, done } = await play(real.approval, "c1", "m1");
  await done;
  const id = real.approval.find((each) => each.frame?.event === "pending_approval").frame.data.id;
  const answers = async (...args: [boolean, "once" | "conversation" | "always", string?]) => {
    calls.length = 0;
    assert.equal(await turns.approve(id, ...args), true);
    return calls;
  };
  const call = (more: Data) => [["approvals.answerApproval", "c1", { requestId: id, ...more }]];
  assert.deepEqual(await answers(true, "once"), call({ decision: "accept" }));
  assert.deepEqual(await answers(true, "conversation"), call({ decision: "accept_for_session" }));
  assert.deepEqual(await answers(true, "always"), call({ decision: "accept_always" }));
  assert.deepEqual(await answers(false, "once", "use mv"), call({ decision: "decline", feedback: "use mv" }));
  assert.equal(await turns.approve("other", true, "once"), false);
});

test("a refusal still arrives when the CLI takes no note", async () => {
  const decisions: Data[] = [];
  const world = engine({
    "approvals.answerApproval": (_chat: never, answer: Data) => {
      decisions.push(answer);
      if (answer.feedback) throw { code: "unsupported", message: "" };
    },
  });
  void world.turns.run("key", input("c1", "m1"), reader().sink);
  await tick();
  await world.push("c1", upTo(real.approval, "pending_approval"));
  assert.equal(await world.turns.approve("runtime-request:2", false, "once", "no"), true);
  assert.deepEqual(decisions.map((each) => each.feedback), ["no", undefined]);
});

const askOf = (updates: Update[]) => updates.find((each) => each.frame?.event === "user_input_request").frame.data;
async function form(steer: boolean) {
  const { chat } = real.form[0].snapshot;
  const world = engine({ "threads.get": () => ({ chat, messages: [], activeTurnId: turnOf(real.form), steer }) });
  const out = reader();
  void world.turns.run("key", input("c2", "m2"), out.sink);
  await tick();
  await world.push("c2", upTo(real.form, "user_input_request"));
  world.calls.length = 0;
  world.sent.length = 0;
  return { ...world, ...out, id: String(askOf(real.form).request_id) };
}
const files = [{ name: "a.txt", mimeType: "text/plain", data: "aGk=" }];

test("a form sends one text for a single choice and a list for a multiple one", async () => {
  const { turns, calls, id } = await form(false);
  assert.equal(await turns.answer(id, { color: ["red"], fruits: ["apple"], reason: ["free"], note: [] }), "sent");
  assert.deepEqual(calls, [["approvals.answerQuestion", "c2", { requestId: id, answers: { color: "red", fruits: ["apple"], reason: "free" } }]]);
  calls.length = 0;
  await turns.answer(id, { color: [] });
  assert.deepEqual(calls, [["approvals.dismissQuestion", "c2", id]]);
});

test("the files of a form go with the answer of their question", async () => {
  const { turns, calls, sent, id } = await form(false);
  assert.equal(await turns.answer(id, { color: ["red"], reason: [] }, { reason: files, note: [] }), "sent");
  assert.equal(await turns.answer(id, {}, { reason: files }), "sent");
  assert.deepEqual(calls, [
    ["approvals.answerQuestion", "c2", { requestId: id, answers: { color: "red" }, attachments: { reason: files } }],
    ["approvals.answerQuestion", "c2", { requestId: id, answers: {}, attachments: { reason: files } }],
  ]);
  calls.length = 0;
  const uploads = { reason: [{ type: "file" as const, id: "f1", name: "a.zip", mimeType: "application/zip", sizeBytes: 3 }] };
  assert.equal(await turns.answer(id, {}, {}, uploads), "sent");
  assert.deepEqual(calls, [["approvals.answerQuestion", "c2", { requestId: id, answers: {}, uploads }]]);
  assert.deepEqual(sent, []);
});

test("a steer goes into the running turn with that turn's account, model and options", async () => {
  const model = { account: "turns_b", model: "big", options: { effort: "high", contextWindow: "1m" } };
  const chat = { ...real.steer[0].snapshot.chat, model };
  let steer: boolean | null = true;
  let active: string | null = turnOf(real.steer);
  const world = engine({ "threads.get": () => withMessage(real.steer, "m1", { chat, activeTurnId: active, steer }) });
  const out = reader();
  const done = world.turns.run("key", input("steer", "m1", { model }), out.sink);
  await tick();
  await world.push("steer", upTo(real.steer, "message_patch"));
  world.sent.length = 0;
  assert.equal(await world.turns.steer("key", "s1", "and this"), "s1");
  assert.deepEqual(world.sent, [
    { chatId: "steer", messageId: "s1", text: "and this", model, permissionMode: "approval-required", interactionMode: "default", folder: "", title: "steer", delivery: "steer" },
  ]);
  steer = false;
  assert.equal(await world.turns.steer("key", "s2", "x"), null, "the CLI takes no message in a turn");
  steer = true;
  active = null;
  assert.equal(await world.turns.steer("key", "s3", "x"), null, "no turn runs");
  await world.push("steer", real.steer.slice(5));
  await done;
  assert.equal(out.text(), "first\n\nsecond");
  assert.equal(await world.turns.steer("key", "s4", "x"), null, "the turn ended");
  assert.equal(world.sent.length, 1);
});

test("a message that went into the running turn shows without the notes for the agent", async () => {
  const notes = '\n\n<skynet_context id="0123456789ab">\nNotes of the app\n</skynet_context>';
  const turnId = turnOf(real.steer);
  const snapshot = withMessage(real.steer, "m1", { activeTurnId: turnId, steer: true });
  const { turns, push, drop } = engine();
  const out = reader();
  const done = turns.run("key", input("steer", "m1"), out.sink);
  await tick();
  await push("steer", upTo(real.steer, "message_patch"));
  drop("steer");
  const steered = { ...snapshot.messages[0], id: "s1", turnId, role: "user" as const, text: `and this${notes}`, frames: [] };
  await push("steer", [{ ...real.steer[0], snapshot: { ...snapshot, messages: [...snapshot.messages, steered] } }]);
  assert.deepEqual(out.all("steer_applied"), [{ ids: ["s1"], text: "and this" }]);
  await push("steer", real.steer.slice(5));
  await done;
});

test("the reader learns which account took the turn over", async () => {
  const same = await play(real.left, "c6", "m6");
  assert.deepEqual(same.all("account_switched"), []);
  const other = await play(real.left, "c6", "m6", { model: { account: "at_limit", model: "default" } });
  assert.deepEqual(other.all("account_switched"), [{ from: "at_limit", to: "turns_a" }]);
});

test("a follow-up reads only its own turn", async () => {
  const at = real.switched.findIndex((each, index) => index > 0 && each.type === "snapshot");
  const { text, done } = await play(real.switched.slice(at), "c8", "m9");
  await done;
  assert.equal(text(), "two\n");
});

test("plan, to-dos and compaction pass with their data", async () => {
  const { all, done } = await play(turn([...real.plan, ...real.todos, ...real.compaction]), "c1", "m1");
  await done;
  assert.deepEqual(all("plan").map((each) => each.text), ["# Plan", "# Plan\n\n1. Fix it"]);
  assert.deepEqual((all("todo_update").at(-1)?.steps as Data[]).map((each) => each.status), ["completed", "completed"]);
  assert.equal(all("compaction_start").length, 1);
  assert.equal(all("compaction")[0].tokens_after, 100);
});

test("a goal that goes back to an old state after a lost connection still arrives", async () => {
  const goal = (status: string) => ({ event: "goal_update", data: { objective: "Ship it", status } });
  const world = await play(turn([goal("active"), goal("paused")]).slice(0, 3), "c1", "m1");
  const answer = { id: "a1", turnId: turnOf(real.approval), role: "assistant", text: "", frames: [goal("active")] };
  await world.push("c1", [{ type: "snapshot", snapshot: { ...real.approval[0].snapshot, activeTurnId: turnOf(real.approval), messages: [answer] } }]);
  assert.deepEqual(world.all("goal_update").map((each) => each.status), ["active", "paused", "active"]);
});

test("a subagent can be stopped, and its text stays out of the reply", async () => {
  const world = await play(turn([...real.subagent, { event: "message_patch", data: { chunk: "Main" } }]), "c1", "m1");
  await world.done;
  assert.equal(world.all("tool_start")[0].stoppable, true);
  assert.equal(world.all("tool_start")[1].stoppable, undefined);
  assert.equal(world.all("done")[0].assistant_message, "Main");
  assert.equal(world.turns.chatOf("agent-1"), "c1");
  assert.equal(await world.turns.stopSubagent("agent-1", "c1"), "cancelled");
  assert.deepEqual(world.calls.at(-1), ["turns.stopSubagent", "c1", "agent-1"]);
});

test("an edit goes back to the point before the message and leaves the files", async () => {
  const user = (id: string, turnId: string, text: string) => ({ id, turnId, role: "user", text, frames: [] });
  const world = engine({
    "threads.get": () => ({ ...real.approval[0].snapshot, messages: [user("a", "t1", "same"), user("b", "t2", "same"), user("c", "t3", "end")] }),
    "checkpoints.list": () => [{ id: "p0", turnId: null, turnNumber: 0 }, { id: "p1", turnId: "t1", turnNumber: 1 }, { id: "p2", turnId: "t2", turnNumber: 2 }],
  });
  const rewinds = async (replaced: { text: string | null; occurrence: number }) => {
    world.calls.length = 0;
    const out = reader();
    void world.turns.run("key", input("c1", "new"), out.sink, { replaced });
    await tick();
    await tick();
    return [world.calls.filter(([name]) => name === "checkpoints.rewind").map(([, , args]) => args), out.all("ERROR").length];
  };
  const back = (checkpointId: string) => [[{ checkpointId, restoreFiles: false }], 0];
  assert.deepEqual(await rewinds({ text: "same", occurrence: 1 }), back("p1"));
  assert.deepEqual(await rewinds({ text: "same", occurrence: 0 }), back("p0"));
  assert.deepEqual(await rewinds({ text: null, occurrence: 0 }), back("p2"));
  assert.deepEqual(await rewinds({ text: "not there", occurrence: 0 }), [[], 1]);
});

test("a retry takes back only a turn that the engine has for the message on view", async () => {
  const user = (id: string, turnId: string, text: string) => ({ id, turnId, role: "user", text, frames: [] });
  const world = engine({
    "threads.get": () => ({ ...real.approval[0].snapshot, messages: [user("a", "t1", "first"), user("b", "t2", "second")] }),
    "checkpoints.list": () => [{ id: "p0", turnId: null, turnNumber: 0 }, { id: "p1", turnId: "t1", turnNumber: 1 }],
  });
  const rewinds = async (text: string | null, shown: string, occurrence = 0, messageId = "new") => {
    world.calls.length = world.sent.length = 0;
    const out = reader();
    void world.turns.run("key", input("c1", messageId), out.sink, { replaced: { text, occurrence: 0, shown: { text: shown, occurrence } } });
    await tick();
    await tick();
    assert.deepEqual([out.all("ERROR").length, world.sent.length], [0, 1]);
    return world.calls.filter(([name]) => name === "checkpoints.rewind").map(([, , args]) => (args as Data).checkpointId);
  };
  assert.deepEqual(await rewinds(null, "second"), ["p1"]);
  assert.deepEqual(await rewinds(null, "third"), [], "the message never reached the engine");
  assert.deepEqual(await rewinds(null, "second", 1), [], "only an older message with the same text is there");
  assert.deepEqual(await rewinds(null, "first"), [], "an older turn is not the one on view");
  assert.deepEqual(await rewinds(null, "second", 0, "b"), [], "the engine has this same send");
  assert.deepEqual(await rewinds("second", "edited"), ["p1"], "the edit did not reach the engine");
  assert.deepEqual(await rewinds("gone", "edited"), [], "the edit took the old turn back, and then the send failed");
  assert.deepEqual(await rewinds("gone", "second"), ["p1"], "the engine has the edit");
});

test("an edit ends when the engine has no earlier messages to give", async () => {
  let reads = 0;
  const message = { id: "a", turnId: "t1", role: "user", text: "same", frames: [] };
  const world = engine({
    "threads.get": () => ({ ...real.approval[0].snapshot, hasEarlier: true, messages: [message] }),
    "threads.loadEarlier": () => {
      if (++reads > 5) throw { code: "refused", message: "no end" };
      return { ...real.approval[0].snapshot, hasEarlier: true, messages: [message] };
    },
    "checkpoints.list": () => [{ id: "p0", turnId: null, turnNumber: 0 }],
  });
  void world.turns.run("key", input("c1", "new"), reader().sink, { replaced: { text: "same", occurrence: 0 } });
  await tick();
  await tick();
  assert.deepEqual([reads, world.sent.length], [1, 1]);
});

test("a refused edit says why with a code, and sends nothing", async () => {
  const user = { id: "a", turnId: "t1", role: "user", text: "same", frames: [] };
  const answer = { id: "b", turnId: "t1", role: "assistant", text: "", frames: [{ event: "done", data: {} }] };
  for (const [failure, code] of [
    [{ code: "refused", reason: "t3_refused", message: "providerThread mismatch" }, "edit_refused"],
    [{ code: "refused", reason: "cli_unsupported", message: "T3 cannot rewind" }, "edit_refused"],
    [{ code: "refused", reason: "no_session", message: "no session" }, "edit_refused"],
    [{ code: "refused", reason: "running", message: "a turn runs" }, "edit_running"],
  ] as const) {
    const world = engine({
      "threads.get": () => ({ ...real.approval[0].snapshot, messages: [user, answer] }),
      "checkpoints.list": () => [{ id: "p0", turnId: null, turnNumber: 0 }],
      "checkpoints.rewind": () => { throw failure; },
    });
    const out = reader();
    await world.turns.run("key", input("c1", "new"), out.sink, { replaced: { text: "same", occurrence: 0 } });
    assert.match(JSON.stringify(out.all("ERROR")), new RegExp(`"${code}"`));
    assert.equal(world.sent.length, 0);
  }
});

test("the text of a message has no copy of the earlier conversation", () => {
  assert.equal(ownText("<earlier_conversation>\nUser: a\n</earlier_conversation>\n\nnew"), "new");
  assert.equal(ownText("plain"), "plain");
  const notes = '\n\n<skynet_context id="0123456789ab">\nNotes of the app\n</skynet_context>';
  assert.equal(ownText(`<earlier_conversation>\nUser: a\n</earlier_conversation>\n\nnew${notes}`), "new");
  assert.equal(ownText(`what is ${notes} for?`), `what is ${notes} for?`);
  const guest = `Message from guest Ada, sent by the owner:\n\nHi${notes}`;
  assert.equal(ownText(guest), guest);
  // The backend puts a space in front when the user wrote that line.
  assert.equal(ownText(` ${guest}`), "Message from guest Ada, sent by the owner:\n\nHi");
});

test("a turn whose end never came is read from the chat itself", async () => {
  const cut = without(real.approval, "done", "turn_end");
  const ended = { ...real.reload[0].snapshot, activeTurnId: null };
  ended.messages = ended.messages.map((each: Update) =>
    each.role === "assistant" ? { ...each, frames: real.approval.filter((update) => update.type === "frame").map((update) => update.frame) } : each,
  );
  const world = engine({ "threads.get": () => ended });
  const out = reader();
  const done = world.turns.run("key", input("c1", "m1"), out.sink);
  await tick();
  await world.push("c1", cut);
  await world.push("c1", [{ type: "chat", snapshot: { ...ended, messages: undefined } }]);
  await done;
  assert.equal(out.all("done").length, 1);
  assert.equal(out.text(), "Hello\n\n\nrm=yes\nEnd\n");
});

test("files go into the running turn only when T3 says that the CLI takes them there", async () => {
  let steerFiles: boolean | null = true;
  const world = engine({ "threads.get": () => withMessage(real.steer, "m1", { activeTurnId: turnOf(real.steer), steer: true, steerFiles }) });
  const done = world.turns.run("key", input("steer", "m1"), reader().sink);
  await tick();
  await world.push("steer", upTo(real.steer, "message_patch"));
  world.sent.length = 0;
  assert.equal(await world.turns.steer("key", "s1", "look", files), "s1");
  assert.deepEqual(world.sent.map((sent) => [sent.delivery, sent.attachments]), [["steer", files]]);
  for (const answer of [false, null]) {
    steerFiles = answer;
    await assert.rejects(world.turns.steer("key", "s2", "look", files), { code: "unsupported" });
  }
  assert.equal(world.sent.length, 1, "T3 would stop the turn for such a message");
  assert.equal(await world.turns.steer("key", "s3", "only text"), "s3");
  await world.push("steer", real.steer.slice(5));
  await done;
});

test("a request of the agent comes once after a reconnect, and its newer state comes too", async () => {
  const pending = { id: "r1", chat_id: "c1", kind: "secret", status: "pending", answerable: true, label: "Key" };
  const saved = { ...pending, status: "saved", answerable: false };
  const { turns, push, drop } = engine();
  const out = reader();
  const done = turns.run("key", input("c1", "m1"), out.sink);
  await tick();
  const [start, first, ...rest] = turn([pending, saved].map((data) => ({ event: "agent_request", data })));
  const again = (frames: Update[]) => ({
    ...start,
    snapshot: {
      ...start.snapshot,
      messages: [
        ...withMessage(real.approval, "m1").messages,
        { id: "a1", turnId: turnOf(real.approval), role: "assistant", text: "", frames: frames.map(({ frame }) => frame) },
      ],
    },
  });
  await push("c1", [start, first]);
  drop("c1");
  await push("c1", [again([first])]);
  assert.deepEqual(out.all("agent_request"), [pending]);
  drop("c1");
  await push("c1", [again([first, rest[0]])]);
  assert.deepEqual(out.all("agent_request"), [pending, saved]);
  await push("c1", rest.slice(1));
  await done;
});

test("a queued message goes again with its id after a lost answer, and never after it may not go any more", async () => {
  const lost = Object.assign(new Error("lost"), { code: "disconnected" });
  let fails = 1;
  const make = () => {
    const world = engine();
    const { start } = world.link;
    world.link.start = async (message) => {
      await start(message);
      if (fails-- > 0) throw lost;
      return message.chatId;
    };
    return world;
  };
  const world = make();
  assert.equal(await world.turns.queue(input("c1", "m1"), () => true), true);
  assert.deepEqual(world.sent.map(({ messageId, delivery }) => [messageId, delivery]), [["m1", "queue"], ["m1", "queue"]]);

  const closed = make();
  assert.equal(await closed.turns.queue(input("c1", "m1"), () => false), false);
  assert.equal(closed.sent.length, 0);
  // The first request can have arrived, so the answer is not "no".
  fails = 1;
  await assert.rejects(closed.turns.queue(input("c1", "m1"), () => closed.sent.length === 0), { code: "disconnected" });
  assert.equal(closed.sent.length, 1);
});

test("a chat with only held messages keeps nobody waiting", async () => {
  const chat = { activeTurnId: null as string | null, queued: [{ turnId: "t", text: "a", held: true }] };
  const { turns } = engine({ "threads.get": () => chat });
  assert.equal(await turns.waits("c1"), false);
  chat.queued[0]!.held = false;
  assert.equal(await turns.waits("c1"), true);
  Object.assign(chat, { queued: [], activeTurnId: "t" });
  assert.equal(await turns.waits("c1"), true);
});
