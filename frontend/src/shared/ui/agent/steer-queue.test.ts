/** Tests for the agent chats' mid-turn steer/queue store and key mapping. */

import assert from "node:assert/strict";
import test, { beforeEach, type MockTimers } from "node:test";

import {
  appendToDraft,
  editableInComposer,
  midTurnKeyAction,
  SteerQueue,
  type SteerChannel,
} from "./steer-queue.ts";

let timers: MockTimers;
beforeEach((context) => {
  context.mock.timers.enable({ apis: ["setTimeout", "Date"] });
  timers = context.mock.timers;
});
const flush = async () => {
  for (let i = 0; i < 5; i++) {
    timers.tick(100);
    await new Promise<void>((resolve) => setImmediate(resolve));
  }
};

test("Stop pauses queued-only input and holds it", async () => {
  const { queue, sent } = setup();
  queue.setBusy(true);
  queue.enqueue("first");
  queue.enqueue("second");
  queue.pause();
  queue.setBusy(true);
  assert.equal(queue.getSnapshot().paused, true);
  queue.setBusy(false);
  await flush();
  assert.deepEqual(sent, []);
  assert.equal(queue.getSnapshot().paused, true);
});

test("Stop leaves withdrawn steers in the paused tray", async () => {
  const { queue, sent } = setup();
  queue.openTurn(fakeChannel());
  queue.steer("unread");
  queue.enqueue("queued");
  await flush();
  queue.pause();
  queue.setBusy(false);
  await flush();
  assert.deepEqual(sent, []);
  assert.deepEqual(queue.getSnapshot().queued.map((q) => q.text), ["unread", "queued"]);
});

test("unknown withdrawal stays uncertain and does not send twice", async () => {
  const { queue, sent } = setup();
  let attempts = 0;
  queue.openTurn({ post: async () => "read", withdraw: async () => {
    attempts += 1;
    throw new TypeError("lost response");
  } });
  queue.steer("only once");
  await flush();
  queue.setBusy(false);
  await flush();
  assert.deepEqual(sent, []);
  assert.equal(attempts, 3);
  assert.deepEqual(queue.getSnapshot().queued.map((q) => q.text), ["only once"]);
});

test("withdraw retries explicit ids and treats missing rows as unknown", async () => {
  const { queue, sent } = setup();
  let attempts = 0;
  queue.openTurn({ post: async () => "unread", withdraw: async (ids) => {
    assert.deepEqual(ids, ["unread"]);
    attempts += 1;
    if (attempts === 1) throw new TypeError("lost response");
    return { ids: [], delivered: [] };
  } });
  queue.steer("retry safely");
  await flush();
  queue.setBusy(false);
  await flush();
  assert.equal(attempts, 2);
  assert.deepEqual(sent, []);
  assert.equal(queue.getSnapshot().queued[0]?.uncertain, true);
});

test("delivered withdrawal cannot be resent without an applied event", async () => {
  const { queue, sent } = setup();
  queue.openTurn({ post: async () => "read", withdraw: async () => ({ ids: [], delivered: ["read"] }) });
  queue.steer("read already");
  await flush();
  queue.setBusy(false);
  await flush();
  assert.deepEqual(sent, []);
  assert.equal(queue.hasPending(), false);
});

for (const action of ["edit", "reorder"] as const) {
  for (const outcome of ["missing", "delivered", "unknown"] as const) {
    test(`${action} handles ${outcome} withdrawal without duplicate sends`, async () => {
      const { queue, sent } = setup();
      let posts = 0;
      queue.openTurn({
        post: async () => `srv-${++posts}`,
        withdraw: async (ids) => {
          assert.deepEqual(ids, ["srv-1"]);
          if (outcome === "unknown") throw new TypeError("offline");
          return { ids: [], delivered: outcome === "delivered" ? ids : [] };
        },
      });
      queue.steer("instruction");
      await flush();
      const id = queue.getSnapshot().steering[0].id;
      if (action === "edit") {
        const editing = queue.edit(id);
        await flush();
        assert.equal(await editing, null);
      } else {
        queue.reorderSteering([id]);
        await flush();
        assert.equal(posts, 1);
      }
      if (outcome === "unknown") {
        queue.setBusy(false);
        await flush();
        assert.equal(queue.getSnapshot().paused, false);
        assert.deepEqual(queue.getSnapshot().queued.map((q) => q.text), ["instruction"]);
      }
      assert.deepEqual(sent, []);
    });
  }
}

test("a user-started turn keeps the paused queue held", async () => {
  const { queue, sent } = setup();
  queue.openTurn({ post: async () => "srv-1", withdraw: async () => { throw new TypeError("offline"); } });
  queue.steer("held");
  queue.pause();
  await flush();
  queue.setBusy(false);
  await flush();
  queue.setBusy(true);
  assert.equal(queue.getSnapshot().paused, true);
  queue.setBusy(false);
  await flush();
  assert.deepEqual(sent, []);
});

test("unknown withdrawal is marked uncertain and does not join a later send", async () => {
  const { queue, sent } = setup();
  queue.openTurn({ post: async () => "srv-1", withdraw: async () => { throw new TypeError("offline"); } });
  queue.steer("uncertain");
  queue.enqueue("certain");
  await flush();
  queue.setBusy(false);
  await flush();
  assert.equal(queue.getSnapshot().queued[0].uncertain, true);
  assert.deepEqual(sent, ["certain"]);
});

test("a missing delivered field is treated as no delivered ids", async () => {
  const { queue, sent } = setup();
  queue.openTurn({ post: async () => "srv-1", withdraw: async () => ({ ids: ["srv-1"] } as never) });
  queue.steer("old response");
  await flush();
  queue.setBusy(false);
  await flush();
  assert.deepEqual(sent, ["old response"]);
});

test("turn end waits for editing so withdrawn text is not sent again", async () => {
  const { queue, sent } = setup();
  let finish: () => void = () => {};
  queue.openTurn({
    post: async () => "srv-1",
    withdraw: () => new Promise((resolve) => {
      finish = () => resolve({ ids: ["srv-1"], delivered: [] });
    }),
  });
  queue.steer("edit me");
  await flush();
  const editing = queue.edit(queue.getSnapshot().steering[0].id);
  await flush();
  queue.setBusy(false);
  finish();
  assert.equal(await editing, "edit me");
  await flush();
  assert.deepEqual(sent, []);
  assert.deepEqual(queue.getSnapshot().queued, []);
});

test("turn end waits for reordering and does not return the same text twice", async () => {
  const { queue, sent } = setup();
  let finish: () => void = () => {};
  queue.openTurn({
    post: async () => "srv-1",
    withdraw: () => new Promise((resolve) => {
      finish = () => resolve({ ids: ["srv-1"], delivered: [] });
    }),
  });
  queue.steer("once");
  await flush();
  const id = queue.getSnapshot().steering[0].id;
  queue.reorderSteering([id]);
  await flush();
  const editing = queue.edit(id);
  queue.setBusy(false);
  finish();
  assert.equal(await editing, null);
  await flush();
  assert.deepEqual(sent, ["once"]);
  assert.deepEqual(queue.getSnapshot().queued, []);
});

interface FakeChannel extends SteerChannel {
  posted: string[];
  unread: Set<string>;
  withdrawCalls: number;
}

function fakeChannel(): FakeChannel {
  const channel: FakeChannel = {
    posted: [],
    unread: new Set(),
    withdrawCalls: 0,
    post: async (text) => {
      channel.posted.push(text);
      const id = `srv-${channel.posted.length}`;
      channel.unread.add(id);
      return id;
    },
    withdraw: async (only) => {
      channel.withdrawCalls += 1;
      const ids = [...channel.unread].filter((id) => !only || only.includes(id));
      for (const id of ids) channel.unread.delete(id);
      return { ids, delivered: only.filter((id) => !ids.includes(id) && channel.posted.some((_, i) => id === `srv-${i + 1}`)) };
    },
  };
  return channel;
}

function setup() {
  const sent: string[] = [];
  const queue = new SteerQueue((text) => sent.push(text));
  return { queue, sent };
}

const key = (k: string, mods: Partial<Record<"shiftKey" | "altKey" | "ctrlKey" | "metaKey", boolean>> = {}) => ({
  key: k,
  shiftKey: false,
  altKey: false,
  ctrlKey: false,
  metaKey: false,
  ...mods,
});

test("Enter and Tab queue while a turn runs, Cmd/Ctrl+Enter steers, Shift+Enter is left alone", () => {
  const ctx = { streaming: true, draft: "hi", queuedCount: 0 };
  assert.equal(midTurnKeyAction(key("Enter"), ctx), "queue");
  assert.equal(midTurnKeyAction(key("Tab"), ctx), "queue");
  assert.equal(midTurnKeyAction(key("Enter", { metaKey: true }), ctx), "steer");
  assert.equal(midTurnKeyAction(key("Enter", { ctrlKey: true }), ctx), "steer");
  assert.equal(midTurnKeyAction(key("Enter", { metaKey: true, shiftKey: true }), ctx), null);
  assert.equal(midTurnKeyAction(key("Enter", { shiftKey: true }), ctx), null);
});

test("the Settings choices for the send key and for follow-ups change what the keys do", () => {
  const base = { streaming: true, draft: "hi", queuedCount: 0 };
  const enter = (command: boolean, choice: object) =>
    midTurnKeyAction(key("Enter", { metaKey: command }), { ...base, ...choice });
  const steers = { followUp: "steer" as const };
  assert.deepEqual([enter(false, steers), enter(true, steers)], ["steer", "queue"]);
  const command = { sendKey: "mod-enter" as const };
  assert.deepEqual([enter(false, command), enter(true, command)], [null, "queue"]);
  const both = { ...command, ...steers };
  assert.deepEqual([enter(false, both), enter(true, both)], [null, "steer"]);
  assert.equal(midTurnKeyAction(key("Tab"), { ...base, ...both }), "queue");
});

test("Cmd+Enter does nothing special when idle or with an empty draft", () => {
  assert.equal(midTurnKeyAction(key("Enter", { metaKey: true }), { streaming: false, draft: "hi", queuedCount: 0 }), null);
  assert.equal(midTurnKeyAction(key("Enter", { metaKey: true }), { streaming: true, draft: " ", queuedCount: 0 }), null);
});

test("interruptWith queues the text and sends it first once the stopped turn ends", async () => {
  const { queue, sent } = setup();
  queue.setBusy(true);
  queue.enqueue("waiting");
  queue.interruptWith("  urgent ");
  queue.pause();
  queue.setBusy(false);
  await flush();
  assert.deepEqual(sent, ["urgent"]);
  assert.deepEqual(queue.getSnapshot().queued.map((q) => q.text), ["waiting"]);
});

test("keys do nothing special when idle or with an empty draft", () => {
  assert.equal(midTurnKeyAction(key("Enter"), { streaming: false, draft: "hi", queuedCount: 0 }), null);
  assert.equal(midTurnKeyAction(key("Tab"), { streaming: false, draft: "hi", queuedCount: 0 }), null);
  assert.equal(midTurnKeyAction(key("Tab"), { streaming: true, draft: "  ", queuedCount: 0 }), null);
});

test("Up in an empty composer recalls only when something is queued", () => {
  assert.equal(midTurnKeyAction(key("ArrowUp"), { streaming: true, draft: "", queuedCount: 1 }), "recall");
  assert.equal(midTurnKeyAction(key("ArrowUp"), { streaming: true, draft: "", queuedCount: 0 }), null);
  assert.equal(midTurnKeyAction(key("ArrowUp"), { streaming: true, draft: "x", queuedCount: 1 }), null);
});

test("steer posts into the open turn and shows as steering until applied", async () => {
  const { queue } = setup();
  const channel = fakeChannel();
  queue.openTurn(channel);
  assert.equal(queue.getSnapshot().canSteer, true);
  queue.steer("use pandas");
  assert.deepEqual(queue.getSnapshot().steering.map((s) => s.text), ["use pandas"]);
  await flush();
  assert.deepEqual(channel.posted, ["use pandas"]);
  queue.applied(["srv-1"]);
  assert.equal(queue.getSnapshot().steering.length, 0);
});

test("a steer applied before its POST resolves is still cleared", async () => {
  const { queue } = setup();
  let resolvePost: (id: string) => void = () => {};
  queue.openTurn({
    post: () => new Promise((resolve) => (resolvePost = resolve)),
    withdraw: async () => ({ ids: [], delivered: [] }),
  });
  queue.steer("early");
  queue.applied(["srv-x"]);
  await flush();
  resolvePost("srv-x");
  await flush();
  assert.equal(queue.getSnapshot().steering.length, 0);
});

test("steer without an open turn falls back to the queue", async () => {
  const { queue, sent } = setup();
  queue.setBusy(true);
  queue.steer("later");
  assert.deepEqual(queue.getSnapshot().queued.map((q) => q.text), ["later"]);
  queue.setBusy(false);
  await flush();
  assert.deepEqual(sent, ["later"]);
});

test("queued follow-ups auto-send one at a time, FIFO, as the chat goes idle", async () => {
  const { queue, sent } = setup();
  queue.setBusy(true);
  queue.enqueue("first");
  queue.enqueue("second");
  await flush();
  assert.deepEqual(sent, []);
  queue.setBusy(false);
  await flush();
  assert.deepEqual(sent, ["first"]);
  assert.deepEqual(queue.getSnapshot().queued.map((q) => q.text), ["second"]);
  // The owner starts the first follow-up's turn, which then ends.
  queue.setBusy(true);
  queue.setBusy(false);
  await flush();
  assert.deepEqual(sent, ["first", "second"]);
});

test("enqueue while idle sends right away", async () => {
  const { queue, sent } = setup();
  queue.enqueue("now");
  await flush();
  assert.deepEqual(sent, ["now"]);
});

test("turn end withdraws unread steers to the front of the queue and sends them next", async () => {
  const { queue, sent } = setup();
  const channel = fakeChannel();
  queue.openTurn(channel);
  queue.enqueue("queued earlier");
  queue.steer("read");
  queue.steer("unread");
  await flush();
  queue.applied(["srv-1"]);
  channel.unread.delete("srv-1");
  queue.setBusy(false);
  await flush();
  assert.equal(channel.withdrawCalls, 1);
  assert.deepEqual(sent, ["unread"]);
  assert.deepEqual(queue.getSnapshot().queued.map((q) => q.text), ["queued earlier"]);
  assert.equal(queue.getSnapshot().steering.length, 0);
});

test("a failed withdraw keeps the user's steers rather than losing them", async () => {
  const { queue, sent } = setup();
  queue.openTurn({
    post: async () => "srv-1",
    withdraw: async () => {
      throw new TypeError("network");
    },
  });
  queue.steer("keep me");
  await flush();
  queue.setBusy(false);
  await flush();
  assert.deepEqual(sent, []);
  assert.equal(queue.getSnapshot().paused, false);
  assert.equal(queue.getSnapshot().queued[0].uncertain, true);
});

test("a rejected steer POST moves the message to the queue", async () => {
  const { queue } = setup();
  queue.openTurn({ post: async () => null, withdraw: async () => ({ ids: [], delivered: [] }) });
  queue.steer("no mailbox");
  await flush();
  assert.equal(queue.getSnapshot().steering.length, 0);
  assert.deepEqual(queue.getSnapshot().queued.map((q) => q.text), ["no mailbox"]);
});

test("Steer during a running turn posts the message at the next step", async () => {
  const { queue } = setup();
  const channel = fakeChannel();
  queue.openTurn(channel);
  queue.enqueue("promote me");
  const id = queue.getSnapshot().queued[0].id;
  queue.promote(id);
  await flush();
  assert.equal(queue.getSnapshot().queued.length, 0);
  assert.deepEqual(channel.posted, ["promote me"]);
});

test("Steer on a paused idle queue sends that message, then the queue continues", async () => {
  const { queue, sent } = setup();
  queue.setBusy(true);
  queue.enqueue("first");
  queue.enqueue("second");
  queue.pause();
  queue.setBusy(false);
  await flush();
  assert.deepEqual(sent, []);
  queue.promote(queue.getSnapshot().queued[1].id);
  assert.deepEqual(sent, ["second"]);
  assert.equal(queue.getSnapshot().paused, false);
  assert.deepEqual(queue.getSnapshot().queued.map((q) => q.text), ["first"]);
  queue.setBusy(false);
  await flush();
  assert.deepEqual(sent, ["second", "first"]);
});

test("interrupt sends the message first once Stop ends the turn, then the queue continues", async () => {
  const { queue, sent } = setup();
  queue.setBusy(true);
  queue.enqueue("first");
  queue.enqueue("second");
  queue.interrupt(queue.getSnapshot().queued[1].id);
  await flush();
  assert.deepEqual(sent, []);
  queue.pause();
  queue.setBusy(false);
  await flush();
  assert.deepEqual(sent, ["second"]);
  assert.equal(queue.getSnapshot().paused, false);
  queue.setBusy(false);
  await flush();
  assert.deepEqual(sent, ["second", "first"]);
});

test("the Stop of a Steer never shows as a paused queue", async () => {
  const { queue, sent } = setup();
  queue.setBusy(true);
  queue.enqueue("now");
  const shown: boolean[] = [];
  queue.subscribe(() => {
    const { paused, interrupting } = queue.getSnapshot();
    shown.push(paused && !interrupting);
  });
  queue.interrupt(queue.getSnapshot().queued[0].id);
  queue.pause();
  queue.setBusy(false);
  await flush();
  assert.deepEqual(sent, ["now"]);
  assert.equal(shown.includes(true), false);
});

test("interrupt waits for unread steers to come back before it sends", async () => {
  const { queue, sent } = setup();
  const channel = fakeChannel();
  queue.openTurn(channel);
  queue.steer("unread");
  queue.enqueue("now");
  await flush();
  queue.interrupt(queue.getSnapshot().queued[0].id);
  queue.pause();
  queue.setBusy(false);
  await flush();
  assert.deepEqual(sent, ["now"]);
  assert.deepEqual(queue.getSnapshot().queued.map((q) => q.text), ["unread"]);
});

test("promote is a no-op when no steerable turn runs", () => {
  const { queue } = setup();
  queue.setBusy(true);
  queue.enqueue("stay");
  queue.promote(queue.getSnapshot().queued[0].id);
  assert.deepEqual(queue.getSnapshot().queued.map((q) => q.text), ["stay"]);
});

test("take pulls an item out of the queue", () => {
  const { queue } = setup();
  queue.setBusy(true);
  queue.enqueue("a");
  queue.enqueue("b");
  const [a, b] = queue.getSnapshot().queued;
  assert.equal(queue.take(a.id), "a");
  assert.equal(queue.take(a.id), null);
  queue.take(b.id);
  assert.equal(queue.getSnapshot().queued.length, 0);
});

test("deleting an unread steer takes it back from the turn", async () => {
  const { queue } = setup();
  const channel = fakeChannel();
  queue.openTurn(channel);
  queue.steer("keep");
  queue.steer("drop");
  await flush();
  queue.remove(queue.getSnapshot().steering[1].id);
  assert.deepEqual(queue.getSnapshot().steering.map((s) => s.text), ["keep", "drop"]);
  assert.equal(queue.getSnapshot().steering[1].pulling, true);
  await flush();
  assert.deepEqual([...channel.unread], ["srv-1"]);
  assert.deepEqual(queue.getSnapshot().steering.map((s) => s.text), ["keep"]);
});

test("editing an unread steer returns its text; a read one returns null", async () => {
  const { queue } = setup();
  const channel = fakeChannel();
  queue.openTurn(channel);
  queue.steer("fix this");
  queue.steer("already read");
  await flush();
  const [first, second] = queue.getSnapshot().steering;
  channel.unread.delete("srv-2");
  assert.equal(await queue.edit(first.id), "fix this");
  assert.equal(await queue.edit(second.id), null);
  assert.equal(channel.unread.size, 0);
});

test("reordering steers reposts the unread ones in the new order", async () => {
  const { queue } = setup();
  const channel = fakeChannel();
  queue.openTurn(channel);
  queue.steer("one");
  queue.steer("two");
  await flush();
  const [one, two] = queue.getSnapshot().steering;
  queue.reorderSteering([two.id, one.id]);
  assert.deepEqual(queue.getSnapshot().steering.map((s) => s.text), ["two", "one"]);
  await flush();
  assert.deepEqual(channel.posted, ["one", "two", "two", "one"]);
  assert.deepEqual([...channel.unread], ["srv-3", "srv-4"]);
});

test("reorderQueued reorders follow-ups and ignores a stale order", () => {
  const { queue } = setup();
  queue.setBusy(true);
  queue.enqueue("a");
  queue.enqueue("b");
  const [a, b] = queue.getSnapshot().queued;
  queue.reorderQueued([b.id, a.id]);
  assert.deepEqual(queue.getSnapshot().queued.map((q) => q.text), ["b", "a"]);
  queue.reorderQueued([a.id]);
  assert.deepEqual(queue.getSnapshot().queued.map((q) => q.text), ["b", "a"]);
});

test("recallLast pulls the newest queued item", () => {
  const { queue } = setup();
  queue.setBusy(true);
  queue.enqueue("older");
  queue.enqueue("newest");
  assert.equal(queue.recallLast(), "newest");
  assert.deepEqual(queue.getSnapshot().queued.map((q) => q.text), ["older"]);
  queue.take(queue.getSnapshot().queued[0].id);
  assert.equal(queue.recallLast(), null);
});

test("appendToDraft appends an edited item to a non-empty draft", () => {
  assert.equal(appendToDraft("", "x"), "x");
  assert.equal(appendToDraft("  ", "x"), "x");
  assert.equal(appendToDraft("draft ", "x"), "draft\nx");
});

test("a later applied event removes an uncertain pulled message", async () => {
  const { queue } = setup();
  queue.openTurn({ post: async () => "server", withdraw: async () => { throw new TypeError("network"); } });
  queue.steer("unknown");
  await flush();
  const editing = queue.edit(queue.getSnapshot().steering[0].id);
  await flush();
  await editing;
  assert.equal(queue.getSnapshot().queued[0].uncertain, true);
  queue.applied(["server"]);
  assert.deepEqual(queue.getSnapshot().queued, []);
});

test("two quick deletes both withdraw their messages", async () => {
  const { queue } = setup();
  const channel = fakeChannel();
  queue.openTurn(channel);
  queue.steer("one");
  queue.steer("two");
  await flush();
  const [one, two] = queue.getSnapshot().steering;
  queue.remove(one.id);
  queue.remove(two.id);
  await flush();
  assert.equal(channel.unread.size, 0);
});

test("remove and edit wait for turn-end withdrawal", async () => {
  const { queue, sent } = setup();
  let finish = () => {};
  let next = 0;
  queue.openTurn({ post: async () => `s${++next}`, withdraw: (ids) => new Promise((resolve) => {
    finish = () => resolve({ ids, delivered: [] });
  }) });
  queue.steer("remove");
  queue.steer("edit");
  await flush();
  const [one, two] = queue.getSnapshot().steering;
  queue.pause();
  queue.setBusy(false);
  await flush();
  queue.remove(one.id);
  const editing = queue.edit(two.id);
  finish();
  assert.equal(await editing, "edit");
  await flush();
  assert.deepEqual(queue.getSnapshot().queued, []);
  assert.deepEqual(sent, []);
});

test("a steer delivered to a stopped turn cannot be resent", async () => {
  const { queue } = setup();
  queue.openTurn({ post: async () => "read", withdraw: async () => ({ ids: [], delivered: ["read"] }) });
  queue.steer("visible");
  await flush();
  queue.pause();
  queue.setBusy(false);
  await flush();
  assert.equal(queue.hasPending(), false);
});

test("a send that starts no turn preserves the item and pauses", async () => {
  const queue = new SteerQueue(() => false);
  queue.enqueue("keep");
  await flush();
  assert.equal(queue.getSnapshot().paused, true);
  assert.equal(queue.getSnapshot().queued[0].text, "keep");
});

test("a rejected post chain does not leave settling stuck", async () => {
  const { queue, sent } = setup();
  queue.openTurn({ post: () => { throw new Error("handler failed"); }, withdraw: async () => ({ ids: [], delivered: [] }) });
  queue.steer("bad post");
  queue.enqueue("next");
  queue.setBusy(false);
  await flush();
  assert.deepEqual(sent, ["next"]);
  assert.equal(queue.getSnapshot().queued[0].text, "bad post");
  assert.equal(queue.getSnapshot().queued[0].uncertain, true);
});

test("withdraw retries wait and do not retry a permanent HTTP error", async () => {
  const { queue } = setup();
  const times: number[] = [];
  queue.openTurn({ post: async () => "s", withdraw: async (ids) => {
    times.push(Date.now());
    if (times.length === 1) throw new TypeError("network");
    return { ids, delivered: [] };
  } });
  queue.steer("retry");
  await flush();
  queue.setBusy(false);
  await flush();
  assert.equal(times.length, 2);
  assert.ok(times[1] - times[0] >= 40);
  let attempts = 0;
  queue.openTurn({ post: async () => "other", withdraw: async () => {
    attempts += 1;
    throw Object.assign(new Error("forbidden"), { status: 403 });
  } });
  queue.steer("hold");
  await flush();
  queue.setBusy(false);
  await flush();
  assert.equal(attempts, 1);
});

test("opening and steering a user turn preserves a paused tray", async () => {
  const { queue, sent } = setup();
  queue.setBusy(true);
  queue.enqueue("held");
  queue.pause();
  queue.setBusy(false);
  queue.openTurn(fakeChannel());
  queue.steer("manual");
  assert.equal(queue.getSnapshot().paused, true);
  queue.setBusy(false);
  await flush();
  assert.deepEqual(sent, []);
});

test("Stop, Retry or Edit on an empty tray does not hold later queued input", async () => {
  const { queue, sent } = setup();
  queue.setBusy(true);
  queue.pause();
  assert.equal(queue.getSnapshot().paused, false);
  queue.setBusy(false);
  await flush();
  queue.setBusy(true);
  queue.enqueue("later");
  queue.setBusy(false);
  await flush();
  assert.deepEqual(sent, ["later"]);
});

test("input queued after the held tray is emptied is a new intent", async () => {
  const { queue, sent } = setup();
  queue.setBusy(true);
  queue.enqueue("held");
  queue.pause();
  queue.setBusy(false);
  await flush();
  const id = queue.getSnapshot().queued[0]!.id;
  assert.equal(queue.take(id), "held");
  queue.setBusy(true);
  queue.enqueue("fresh");
  queue.setBusy(false);
  await flush();
  assert.deepEqual(sent, ["fresh"]);
});

test("a failed turn holds queued input instead of starting another paid turn", async () => {
  const { queue, sent } = setup();
  queue.setBusy(true);
  queue.enqueue("next");
  queue.setBusy(false, true);
  await flush();
  assert.deepEqual(sent, []);
  assert.equal(queue.getSnapshot().paused, true);
});

test("a failed steerable turn returns unread steers to the held tray", async () => {
  const { queue, sent } = setup();
  queue.openTurn(fakeChannel());
  queue.steer("unread");
  await flush();
  queue.setBusy(false, true);
  await flush();
  assert.deepEqual(sent, []);
  assert.deepEqual(queue.getSnapshot().queued.map((q) => q.text), ["unread"]);
  assert.equal(queue.getSnapshot().paused, true);
});

for (const hold of ["failure", "Stop"]) {
  test(`release ends the hold of a failed turn, not of a Stop (${hold})`, async () => {
    const { queue, sent } = setup();
    queue.setBusy(true);
    queue.enqueue("first");
    if (hold === "Stop") queue.pause();
    queue.setBusy(false, true);
    await flush();
    assert.deepEqual([sent, queue.getSnapshot().paused], [[], true]);
    queue.release(true);
    queue.setBusy(true);
    queue.setBusy(false);
    await flush();
    assert.deepEqual(sent, hold === "Stop" ? [] : ["first"]);
  });
}

test("a message with files goes as its own turn with them, never as text only", async () => {
  const sent: unknown[] = [];
  const queue = new SteerQueue((text, extra) => void sent.push([text, extra]));
  const extra = { media: [{ id: "f1", name: "a.png", kind: "image" }] } as never;
  queue.openTurn({ post: async () => assert.fail("steered"), withdraw: async () => ({ ids: [] }) });
  queue.enqueue("later");
  queue.enqueue("", extra, true);
  queue.enqueue("hidden", { hidden: true });
  const [first] = queue.getSnapshot().queued;
  queue.promote(first!.id);
  assert.equal(queue.recallLast(), null);
  assert.deepEqual(queue.getSnapshot().queued.map((m) => m.text), ["", "later"]);
  queue.reorderQueued(queue.getSnapshot().queued.map((m) => m.id).reverse());
  assert.deepEqual(queue.getSnapshot().queued.map((m) => m.text), ["later", ""]);
  for (let i = 0; i < 3; i++) {
    queue.setBusy(false);
    await flush();
  }
  assert.deepEqual(sent, [["hidden", { hidden: true }], ["later", undefined], ["", extra]]);
});

test("each way that a hold ends or stays", async () => {
  type Queue = SteerQueue;
  const HOLDS: Record<string, (q: Queue) => void> = {
    failure: (q) => q.setBusy(false, true),
    stop: (q) => (q.pause(), q.setBusy(false)),
  };
  const EXITS: Record<string, (q: Queue) => void> = {
    "the failed message goes again": (q) => q.release(true),
    "another message goes": (q) => q.release(false),
    "a new follow-up waits": (q) => (q.setBusy(true), q.enqueue("new")),
    nothing: () => {},
  };
  const rows: Record<string, string[]> = {};
  for (const [hold, start] of Object.entries(HOLDS)) {
    for (const tray of ["visible", "hidden"]) {
      const ended = (rows[`${hold}, ${tray}`] = [] as string[]);
      for (const [exit, leave] of Object.entries(EXITS)) {
        const { queue } = setup();
        queue.setBusy(true);
        queue.enqueue("first", tray === "hidden" ? { hidden: true } : undefined);
        start(queue);
        assert.equal(queue.getSnapshot().paused, true);
        leave(queue);
        if (!queue.getSnapshot().paused) ended.push(exit);
      }
    }
  }
  const any = ["the failed message goes again", "another message goes", "a new follow-up waits"];
  assert.deepEqual(rows, {
    "failure, visible": ["the failed message goes again"],
    "failure, hidden": any,
    "stop, visible": [],
    "stop, hidden": any,
  });
});

/** A queue in a chat whose mode the test changes, and what it sent in which mode. */
function modeSetup() {
  const chat: { mode?: "default" | "plan" } = { mode: "default" };
  const sent: [string, string | undefined][] = [];
  const queue = new SteerQueue();
  queue.setSend((text, _extra, mode) => void sent.push([text as string, mode]), () => chat.mode);
  return { chat, sent, queue };
}

test("each follow-up goes in the mode it was written in, in any order", async () => {
  const { chat, sent, queue } = modeSetup();
  queue.setBusy(true);
  queue.enqueue("change it");
  chat.mode = "plan";
  queue.enqueue("plan it");
  chat.mode = "default";
  const [change, plan] = queue.getSnapshot().queued.map((item) => item.id);
  queue.reorderQueued([plan!, change!]);
  chat.mode = "plan";
  queue.setBusy(false);
  await flush();
  queue.setBusy(false);
  await flush();
  assert.deepEqual(sent, [["plan it", "plan"], ["change it", "default"]]);
});

test("a send now, a refused send and a move to another chat keep the mode", async () => {
  const { chat, sent, queue } = modeSetup();
  chat.mode = "plan";
  queue.setBusy(true);
  queue.interruptWith("plan it");
  chat.mode = "default";
  queue.setSend(() => false);
  queue.setBusy(false);
  await flush();
  assert.equal(queue.getSnapshot().queued[0]?.mode, "plan");
  queue.setSend((text, _extra, mode) => void sent.push([text as string, mode]));
  queue.promote(queue.getSnapshot().queued[0]!.id);
  assert.deepEqual(sent, [["plan it", "plan"]]);

  const old = modeSetup();
  old.chat.mode = "plan";
  old.queue.setBusy(true);
  old.queue.enqueue("later");
  assert.deepEqual(old.queue.drain().map((item) => item.mode), ["plan"]);
});

test("a message written in plan mode does not join a turn that can change files", async () => {
  const { chat, sent, queue } = modeSetup();
  const channel = fakeChannel();
  queue.setBusy(true);
  queue.openTurn(channel);
  chat.mode = "plan";
  queue.steer("plan it");
  queue.promote(queue.getSnapshot().queued[0]!.id);
  await flush();
  const { queued, steering } = queue.getSnapshot();
  assert.deepEqual([queued.map((item) => item.text), steering.length, channel.posted.length], [["plan it"], 0, 0]);
  queue.setBusy(false);
  await flush();
  assert.deepEqual(sent, [["plan it", "plan"]]);
});

test("a plan message that cannot join the running turn keeps its place", async () => {
  const { chat, queue } = modeSetup();
  const channel = fakeChannel();
  queue.setBusy(true);
  queue.openTurn(channel);
  chat.mode = "plan";
  queue.enqueue("plan it");
  chat.mode = "default";
  queue.enqueue("change it");
  queue.promote(queue.getSnapshot().queued[0]!.id);
  await flush();
  assert.deepEqual(queue.getSnapshot().queued.map((item) => item.text), ["plan it", "change it"]);
  assert.equal(channel.posted.length, 0);
});

// The tray does not show a hidden message, so only the server can refuse it where the user sees it.
test("a long hidden message does not hold the queue, and a long visible one does", async () => {
  for (const hidden of [true, false]) {
    const sent: string[] = [];
    const queue = new SteerQueue((text) => void sent.push(text as string), 5);
    queue.setBusy(true);
    queue.enqueue("too long", hidden ? { hidden: true } : undefined);
    queue.enqueue("next");
    queue.setBusy(false);
    await flush();
    assert.deepEqual(sent, hidden ? ["too long"] : []);
    assert.equal(queue.getSnapshot().paused, !hidden);
  }
});

test("only the item that the user sent from the marked tray goes without plan mode", async () => {
  for (const act of ["promote", "interrupt"] as const) {
    const calls: [string, boolean | undefined][] = [];
    const queue = new SteerQueue();
    queue.setSend((text, _extra, _mode, withoutPlan) => {
      calls.push([text as string, withoutPlan]);
      return Boolean(withoutPlan);
    }, () => "plan");
    queue.setBusy(true);
    queue.enqueue("one");
    queue.enqueue("two");
    queue.setBusy(false);
    await flush();
    assert.deepEqual(queue.getSnapshot().queued.map((item) => item.text), ["one", "two"]);
    queue[act](queue.getSnapshot().queued[1]!.id, true);
    await flush();
    assert.deepEqual(calls, [["one", false], ["two", true]]);
    assert.deepEqual(queue.getSnapshot().queued.map((item) => item.text), ["one"]);
  }
});

test("a steer that the turn did not read goes later in the mode it was written in", async () => {
  const { chat, sent, queue } = modeSetup();
  const channel = fakeChannel();
  chat.mode = "plan";
  queue.setBusy(true);
  queue.openTurn({ ...channel, plans: true });
  queue.steer("plan it");
  assert.equal(queue.getSnapshot().steering[0]?.mode, "plan");
  await flush();
  chat.mode = "default";
  queue.setBusy(false);
  await flush();
  await flush();
  assert.deepEqual(sent, [["plan it", "plan"]]);
});

test("a follow-up with no stored mode goes in the chat's mode, as before", async () => {
  const { chat, sent, queue } = modeSetup();
  chat.mode = undefined;
  queue.setBusy(true);
  queue.enqueue("go");
  assert.equal("mode" in queue.getSnapshot().queued[0]!, false);
  queue.setBusy(false);
  await flush();
  assert.deepEqual(sent, [["go", undefined]]);
});

test("Cmd+Shift+Enter, or Cmd+Enter with nothing to send, sends the oldest queued message now", () => {
  const ctx = { streaming: true, draft: "", queuedCount: 2 };
  assert.equal(midTurnKeyAction(key("Enter", { metaKey: true }), ctx), "send-now");
  assert.equal(midTurnKeyAction(key("Enter", { ctrlKey: true }), { ...ctx, streaming: false }), "send-now");
  assert.equal(midTurnKeyAction(key("Enter", { metaKey: true, shiftKey: true }), { ...ctx, draft: "hi" }), "send-now");
  assert.equal(midTurnKeyAction(key("Enter", { metaKey: true }), { ...ctx, draft: "hi" }), "steer");
  assert.equal(midTurnKeyAction(key("Enter", { metaKey: true }), { ...ctx, holdsMore: true }), null);
});

test("Resume sends the first held message, and the rest follow", async () => {
  const { queue, sent } = setup();
  queue.setBusy(true);
  queue.enqueue("one");
  queue.enqueue("two");
  queue.pause();
  queue.setBusy(false);
  await Promise.resolve();
  assert.deepEqual(sent, []);
  queue.resume();
  assert.deepEqual(sent, ["one"]);
  queue.setBusy(false);
  await Promise.resolve();
  assert.deepEqual(sent, ["one", "two"]);
});

test("Resume during a turn sends nothing until the turn ends", async () => {
  const { queue, sent } = setup();
  queue.setBusy(true);
  queue.enqueue("one");
  queue.pause();
  queue.resume();
  assert.deepEqual([sent, queue.getSnapshot().paused], [[], false]);
  queue.setBusy(false);
  await Promise.resolve();
  assert.deepEqual(sent, ["one"]);
});

test("a queue comes back from its record held, and the record follows what is left", async () => {
  const sent: string[] = [];
  const writes: string[][] = [];
  const queue = new SteerQueue((text) => sent.push(text as string));
  queue.enqueue("hidden", { hidden: true });
  const record = {
    key: "chat",
    read: () => [{ text: "one" }, { text: "two" }],
    write: (items: readonly { text: string }[]) => writes.push(items.map((item) => item.text)),
  };
  queue.keepIn(record);
  queue.keepIn(record);
  await Promise.resolve();
  assert.deepEqual(sent, []);
  assert.deepEqual(queue.getSnapshot().queued.map((item) => item.text), ["one", "two"]);
  assert.equal(queue.getSnapshot().paused, true);
  queue.promote(queue.getSnapshot().queued[0]!.id);
  assert.deepEqual(sent, ["one"]);
  assert.deepEqual(writes, [["one", "two"], ["two"]]);
});

test("a chat that another window takes keeps its queue in the record", () => {
  const queue = new SteerQueue();
  const writes: unknown[] = [];
  queue.setBusy(true);
  queue.keepIn({ key: "chat", read: () => [], write: (items) => writes.push(items.map((item) => item.text)) });
  queue.enqueue("later");
  queue.leave();
  assert.deepEqual(queue.getSnapshot().queued, []);
  assert.deepEqual(writes, [["later"]]);
});

test("a message with files goes back to the composer; one that changes the chat does not", () => {
  const item = { id: "1", text: "look" };
  assert.equal(editableInComposer({ ...item, extra: { media: [], modelTags: [] } }), true);
  assert.equal(editableInComposer({ ...item, extra: { wizardState: {} } }), false);
  assert.equal(editableInComposer({ ...item, extra: { hidden: true } }), false);
});

const picture = { media: [{ id: "shot", name: "shot.png", kind: "image" as const, url: "blob:shot" }] };

test("a message with files joins a turn that takes files", async () => {
  const { queue, sent } = setup();
  const posted: unknown[] = [];
  queue.setBusy(true);
  queue.openTurn({ post: async (message, media) => (posted.push([message, media]), "s1"), withdraw: async () => ({ ids: [], delivered: [] }), files: () => true });
  assert.equal(queue.getSnapshot().files, "join");
  queue.steer("", undefined, picture);
  await flush();
  assert.deepEqual(posted, [["", picture.media]]);
  assert.deepEqual(queue.getSnapshot().queued, []);
  // A waiting message with only files can still go now; one with more than files cannot.
  queue.enqueue("later", picture);
  queue.enqueue("tagged", { ...picture, modelTags: [{ start: 0 }] } as never);
  for (const { id } of queue.getSnapshot().queued) queue.promote(id);
  await flush();
  assert.deepEqual(posted.slice(1), [["later", picture.media]]);
  assert.deepEqual(queue.getSnapshot().queued.map((item) => item.text), ["tagged"]);
  assert.deepEqual(sent, []);
});

test("a message with files waits, with its files, when the CLI takes none in a turn", async () => {
  const { queue } = setup();
  let takes = true;
  let posts = 0;
  queue.setBusy(true);
  queue.openTurn({
    post: async () => {
      posts += 1;
      takes = false;
      return null;
    },
    withdraw: async () => ({ ids: [], delivered: [] }),
    files: () => takes,
  });
  queue.steer("first", undefined, picture);
  await flush();
  queue.steer("second", undefined, picture);
  await flush();
  const { files, queued } = queue.getSnapshot();
  assert.equal(posts, 1);
  assert.equal(files, "wait");
  assert.deepEqual(queued.map((item) => [item.text, item.extra]), [["first", picture], ["second", picture]]);
});

test("without a word about files, a turn takes text only", async () => {
  const { queue } = setup();
  queue.setBusy(true);
  queue.openTurn({ post: async () => assert.fail("sent"), withdraw: async () => ({ ids: [], delivered: [] }) });
  queue.steer("see", undefined, picture);
  await flush();
  assert.equal(queue.getSnapshot().files, undefined);
  assert.deepEqual(queue.getSnapshot().queued.map((item) => item.extra), [picture]);
});

/** The queue that all windows of a chat share. `hold` keeps each message on its way until `go`. */
function shared(hold = false) {
  const list: string[] = [];
  const ways: Array<() => void> = [];
  let answer: () => boolean = () => true;
  const channel = (more: Partial<SteerChannel> = {}): SteerChannel => ({
    ...fakeChannel(),
    queue: async (item, open) => {
      if (hold) await new Promise<void>((resolve) => ways.push(resolve));
      if (!open()) return false;
      const taken = answer();
      if (taken) list.push(item.text);
      return taken;
    },
    waits: async () => list.length > 0,
    ...more,
  });
  return { list, channel, go: () => ways.splice(0).forEach((way) => way()), answers: (next: () => boolean) => (answer = next) };
}
const texts = (queue: SteerQueue) => queue.getSnapshot().queued.map((item) => item.text);

test("two windows put their follow-ups in the one shared queue, and no window sends them again", async () => {
  const chat = shared();
  const [one, two] = [setup(), setup()];
  one.queue.openTurn(chat.channel());
  two.queue.openTurn(chat.channel());
  one.queue.enqueue("first");
  await flush();
  two.queue.enqueue("second");
  one.queue.enqueue("third");
  await flush();
  assert.deepEqual(chat.list, ["first", "second", "third"]);
  for (const { queue, sent } of [one, two]) {
    assert.deepEqual(texts(queue), []);
    queue.setBusy(false);
    await flush();
    assert.deepEqual(sent, []);
  }
});

test("a turn that ends while a follow-up is on its way does not send it too", async () => {
  const chat = shared(true);
  const { queue, sent } = setup();
  queue.openTurn(chat.channel());
  queue.enqueue("once");
  await flush();
  assert.equal(queue.getSnapshot().queued[0]!.pulling, true);
  queue.setBusy(false);
  await flush();
  assert.deepEqual(sent, []);
  chat.go();
  await flush();
  assert.deepEqual([chat.list, sent, texts(queue)], [["once"], [], []]);
});

test("nobody takes, edits or sends a follow-up on its way", async () => {
  const chat = shared(true);
  const { queue, sent } = setup();
  queue.openTurn(chat.channel());
  queue.enqueue("once");
  await flush();
  const { id } = queue.getSnapshot().queued[0]!;
  queue.remove(id);
  queue.promote(id);
  queue.interrupt(id);
  assert.equal(await queue.edit(id), null);
  assert.equal(queue.recallLast(), null);
  assert.deepEqual(queue.drain(), []);
  chat.go();
  await flush();
  assert.deepEqual([chat.list, sent, queue.getSnapshot().steering], [["once"], [], []]);
});

test("Stop keeps a follow-up that did not go yet in the held tray", async () => {
  const chat = shared(true);
  const { queue, sent } = setup();
  queue.openTurn(chat.channel());
  queue.enqueue("waits");
  await flush();
  queue.pause();
  queue.setBusy(false);
  chat.go();
  await flush();
  assert.deepEqual([chat.list, sent, texts(queue)], [[], [], ["waits"]]);
  assert.equal(queue.getSnapshot().queued[0]!.pulling, undefined);
});

test("a follow-up with a lost answer waits for the user", async () => {
  const chat = shared();
  const { queue, sent } = setup();
  chat.answers(() => {
    throw new TypeError("lost");
  });
  queue.openTurn(chat.channel());
  queue.enqueue("maybe");
  await flush();
  queue.setBusy(false);
  await flush();
  assert.deepEqual([sent, texts(queue)], [[], ["maybe"]]);
  assert.equal(queue.getSnapshot().queued[0]!.uncertain, true);
});

test("a refused follow-up keeps its place before the later ones and goes after the shared queue", async () => {
  const chat = shared();
  chat.list.push("of another window");
  chat.answers(() => false);
  const { queue, sent } = setup();
  queue.openTurn(chat.channel());
  queue.enqueue("first");
  queue.enqueue("second");
  chat.answers(() => (chat.answers(() => true), false));
  await flush();
  assert.deepEqual([chat.list, texts(queue)], [["of another window"], ["first", "second"]]);
  queue.setBusy(false);
  await flush();
  assert.deepEqual(sent, []);
  chat.list.pop();
  timers.tick(2_000);
  await flush();
  assert.deepEqual(sent, ["first"]);
});

test("a message with more than text and files, or another mode, stays in this window", async () => {
  const chat = shared();
  const { queue } = setup();
  queue.openTurn(chat.channel());
  queue.enqueue("tagged", { hidden: true });
  await flush();
  assert.deepEqual(chat.list, []);
  queue.clear();
  queue.enqueue("plan it", undefined, false, "plan");
  await flush();
  assert.deepEqual([chat.list, texts(queue)], [[], ["plan it"]]);
});
