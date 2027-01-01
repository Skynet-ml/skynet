/** The read marks and the order of the chats live in T3, on a real server. */
import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { setTimeout as sleep } from "node:timers/promises";
import { moveId } from "../../frontend/src/features/sidebar/lib/chat-order.ts";
import { startTurnsChat } from "../fake/turns-chat.ts";
import { T3Connection } from "../src/connection.ts";
import { newCommandId } from "../src/ids.ts";
import { createOrganise } from "../src/organise.ts";
import { Shell } from "../src/shell.ts";
import { id as t3Id } from "../src/t3.ts";

let run: Awaited<ReturnType<typeof startTurnsChat>>;
before(async () => { run = await startTurnsChat(); });
after(() => run?.close());

const summary = async (chatId: string) => {
  const chat = (await run.chat.threads.list()).find(({ id }) => id === chatId);
  assert.ok(chat);
  return chat;
};
const unread = async (chatId: string) => (await summary(chatId)).unread;
/** The given chats as the list shows them. */
const order = async (...chatIds: string[]) =>
  (await run.chat.threads.list())
    .filter(({ id, orderKey }) => chatIds.includes(id) && orderKey !== null)
    .sort((a, b) => (a.orderKey! < b.orderKey! ? -1 : 1))
    .map(({ id }) => id);

async function answered(chatId: string) {
  const chat = await run.open(chatId);
  await chat.send("hello");
  await chat.ends(1);
  for (let tries = 0; (await summary(chatId)).status !== "idle" && tries < 100; tries++) await sleep(50);
  return chat;
}

test("a chat is read, then a new answer makes it unread, in each window", async () => {
  const chat = await answered("read");
  assert.equal(await unread("read"), null, "Skynet gave no read mark yet");
  await run.chat.threads.markRead("read");
  assert.equal(await unread("read"), false);
  await chat.send("again");
  await chat.ends(2);
  for (let tries = 0; !(await unread("read")) && tries < 100; tries++) await sleep(50);
  assert.equal(await unread("read"), true);
  await run.chat.threads.markRead("read");
  assert.equal(await unread("read"), false);
});

test("the user marks a chat as unread, and an old read mark does not take it away", async () => {
  await answered("mark");
  await run.chat.threads.markUnread("mark");
  assert.equal(await unread("mark"), true);
  await run.chat.threads.markRead("mark", "2020-01-01T00:00:00.000Z");
  assert.equal(await unread("mark"), true);
  await run.chat.threads.markRead("mark");
  assert.equal(await unread("mark"), false);
});

test("a read mark from before the last answer shows the chat as unread", async () => {
  await answered("copied");
  await run.chat.threads.markRead("copied", "2020-01-01T00:00:00.000Z");
  assert.equal(await unread("copied"), true);
});

test("a read mark that is not possible", async () => {
  await run.open("empty");
  await assert.rejects(run.chat.threads.markUnread("empty"), { code: "refused" });
  await assert.rejects(run.chat.threads.markRead("empty", "soon"), { code: "invalid" });
  await assert.rejects(run.chat.threads.markRead("nothing"), { code: "not_found" });
});

test("the chats keep the order of the user, and a new chat comes first", async () => {
  for (const id of ["a", "b", "c", "d"]) await run.open(id);
  assert.deepEqual(await order("a", "b", "c", "d"), ["d", "c", "b", "a"]);
  await run.chat.organise.setOrder(["c", "b", "a", "d"]);
  assert.deepEqual(await order("a", "b", "c", "d"), ["c", "b", "a", "d"]);
  await run.chat.organise.setOrder(["d", "a", "b", "c"]);
  assert.deepEqual(await order("a", "b", "c", "d"), ["d", "a", "b", "c"]);
  await run.open("e");
  assert.deepEqual(await order("a", "b", "c", "d", "e"), ["e", "d", "a", "b", "c"]);
  await run.chat.organise.setDone("a", true);
  assert.equal((await summary("a")).orderKey, null);
  await run.chat.organise.setOrder(["a", "c", "unknown", "b"]);
  assert.deepEqual(await order("b", "c"), ["c", "b"]);
});

test("pinned chats have their own order, and two moves at once both count", async () => {
  for (const id of ["p1", "p2", "p3"]) {
    await run.open(id);
    await run.chat.threads.setPinned(id, true);
  }
  assert.deepEqual(await order("p1", "p2", "p3"), ["p3", "p2", "p1"]);
  await Promise.all([run.chat.organise.setOrder(["p1", "p3", "p2"]), run.chat.organise.setOrder(["p2", "p1", "p3"])]);
  assert.deepEqual(await order("p1", "p2", "p3"), ["p2", "p1", "p3"]);
});

test("the moves of two windows both stay, in both orders, also with the old list of the other", async () => {
  for (const [first, second] of [[0, 1], [1, 0]] as const) {
    await run.chat.organise.setOrder(["p1", "p2", "p3"]);
    // Each window saw p1, p2, p3. One moved p3 to the top, the other moved p1 to the end.
    const moves = [[["p3", "p1", "p2"], ["p3"]], [["p2", "p3", "p1"], ["p1"]]] as const;
    await Promise.all([moves[first], moves[second]].map(([ids, moved]) => run.chat.organise.setOrder(ids, moved)));
    // A moved chat goes after the neighbour that its own window showed, so p1 follows p3 where p3 is now.
    const now = await order("p1", "p2", "p3");
    assert.deepEqual(now, first === 0 ? ["p3", "p1", "p2"] : ["p3", "p2", "p1"]);
  }
  await run.chat.organise.setOrder(["p1", "p2", "p3"], []);
  assert.deepEqual(await order("p1", "p2", "p3"), ["p3", "p2", "p1"], "a list without a moved chat changes nothing");
  await run.chat.organise.setOrder(["p2", "p1", "p3"]);
});

test("a move in one group of the list goes past the chats of the other groups", async () => {
  const all = ["g1", "x", "g2", "y", "g3"];
  for (const id of all) await run.open(id);
  // The sidebar shows g1, g2, g3 in one group. Each move gives the new order of that group.
  for (const [group, moved] of [
    [["g2", "g1", "g3"], "g1"],
    [["g2", "g1", "g3"], "g2"],
    [["g1", "g3", "g2"], "g2"],
    [["g2", "g3", "g1"], "g1"],
    [["g3", "g1", "g2"], "g3"],
  ] as const) {
    await run.chat.organise.setOrder(all);
    // "web" is not a chat of the engine.
    const shown = ["g1", "x", "web", "g2", "y", "g3"];
    const ids = moveId(shown, shown, group, moved).filter((id) => id !== "web");
    await run.chat.organise.setOrder(ids, [moved]);
    assert.deepEqual(await order("g1", "g2", "g3"), group);
    assert.deepEqual(await order(...all), ids);
  }
});

test("a move tells the keys that the chats have now, and if T3 gave new keys to other chats too", async () => {
  for (const id of ["k1", "k2", "k3"]) await run.open(id);
  const keys = async () =>
    Object.fromEntries(await Promise.all(["k1", "k2", "k3"].map(async (id) => [id, (await summary(id)).orderKey])));
  const before = await keys();
  const one = await run.chat.organise.setOrder(["k2", "k3", "k1"], ["k2"]);
  assert.deepEqual(one, { keys: await keys(), rewritten: false });
  assert.deepEqual([one.keys.k1, one.keys.k3], [before.k1, before.k3]);
  const all = await run.chat.organise.setOrder(["k1", "k3", "k2"]);
  assert.deepEqual(all, { keys: await keys(), rewritten: true });
  assert.deepEqual(await run.chat.organise.setOrder(["k1", "k3", "k2"]), { keys: all.keys, rewritten: false });
});

test("a move past the next chat gives only the moved chat a new key", async () => {
  const all = ["n1", "n2", "n3", "n4"];
  for (const id of all) await run.open(id);
  await run.chat.organise.setOrder(all);
  const key = async (id: string) => (await summary(id)).orderKey;
  const before = await Promise.all(all.map(key));
  const down = await run.chat.organise.setOrder(["n1", "n3", "n2", "n4"], ["n2"]);
  assert.equal(down.rewritten, false);
  assert.deepEqual([await key("n1"), await key("n3"), await key("n4")], [before[0], before[2], before[3]]);
  const moved = await key("n2");
  await run.chat.organise.setOrder(all, ["n3"]);
  assert.equal(await key("n2"), moved);
  assert.deepEqual(await order(...all), all);
});

test("a move between two chats with the same key leaves the other chats in place, also one that the list lacks", async () => {
  const fresh = await startTurnsChat();
  let connection: T3Connection | undefined;
  let shell: Shell | undefined;
  try {
    const all = ["e1", "e2", "e3", "away", "e4"];
    for (const id of all) await fresh.open(id);
    // T3 takes one client for each token, and only a raw command can give two chats the same key, as two devices can.
    await fresh.chat.close();
    connection = await T3Connection.connect({ httpBaseUrl: fresh.sidecar.httpBaseUrl, credential: fresh.sidecar.bootstrapToken });
    shell = new Shell(connection);
    const now = shell;
    await now.ready();
    for (const [chatId, orderKey] of [["e1", "g"], ["e2", "m"], ["e3", "m"], ["away", "n"], ["e4", "t"]] as const) {
      await connection.command({ type: "thread.active.reorder", commandId: newCommandId(), threadId: t3Id<never>(chatId), orderKey });
      await now.until(() => (now.thread(chatId).activeOrderKey === orderKey ? true : undefined));
    }
    const { keys, rewritten } = await createOrganise({ connection, shell }).setOrder(["e1", "e2", "e4", "e3"], ["e4"]);
    assert.equal(rewritten, true);
    const key = (chatId: string) => now.thread(chatId).activeOrderKey!;
    assert.deepEqual([...all].sort((one, two) => (key(one) < key(two) ? -1 : 1)), ["e1", "e2", "e4", "e3", "away"]);
    assert.deepEqual([keys.e1, keys.e3, key("away")], ["g", "m", "n"]);
  } finally {
    shell?.close();
    await connection?.close();
    await fresh.close();
  }
});

test("an old order does not replace the order that T3 has", async () => {
  await run.chat.organise.adoptOrder(["p3", "p1", "p2"]);
  assert.deepEqual(await order("p1", "p2", "p3"), ["p2", "p1", "p3"]);
});

test("the order from before moves to T3 once", async () => {
  const fresh = await startTurnsChat();
  try {
    for (const id of ["x", "y", "z"]) await fresh.open(id);
    const ids = async () => [...(await fresh.chat.threads.list())].sort((a, b) => (a.orderKey! < b.orderKey! ? -1 : 1)).map(({ id }) => id);
    await fresh.chat.organise.adoptOrder(["y", "x", "z"]);
    assert.deepEqual(await ids(), ["y", "x", "z"]);
    await fresh.chat.organise.adoptOrder(["z", "y", "x"]);
    assert.deepEqual(await ids(), ["y", "x", "z"]);
  } finally {
    await fresh.close();
  }
});
