/*
 * While the panel is closed, the inbox polls only the counts and reads the list
 * when they change. use-inbox.render.test.ts runs this file through jiti.
 */
import assert from "node:assert/strict";
import { after, afterEach, beforeEach, mock, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  sessionStorage: dom.window.sessionStorage,
  localStorage: dom.window.localStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
let hidden = false;
Object.defineProperty(dom.window.document, "hidden", { configurable: true, get: () => hidden });
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = {
  apiUrl: "https://api.example.test",
};

let requests: string[] = [];
/** Holds the next read mark until it resolves. */
let holdRead: Promise<void> | null = null;
let readDown = false;
let ids: string[] = [];
let counts = { focused: 0, everything: 0 };
let listDown = false;
/** The cursor that the next list answers carry. */
let nextCursor: string | null = null;
/** Runs once, right after the server took the snapshot of the next answer. */
let afterSnapshot: (() => void) | null = null;
/** Holds the next counts answer until it resolves. */
let holdCounts: Promise<void> | null = null;
/** Holds the next list answer until it resolves. */
let holdList: Promise<void> | null = null;
function snapshotTaken() {
  const run = afterSnapshot;
  afterSnapshot = null;
  run?.();
}
/** The server refuses the clear. */
let clearDown = false;
/** The server refuses to remove this one item. */
let clearDownAt = "";
let removed: string[] = [];
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const { pathname } = new URL(String(input));
  if (init?.method === "DELETE") {
    if (clearDown) return Response.json({ detail: "down" }, { status: 500 });
    const id = pathname.split("/").at(-1)!;
    if (id === clearDownAt) return Response.json({ detail: "down" }, { status: 500 });
    removed.push(id === "notifications" ? "all" : id);
    ids = id === "notifications" ? [] : ids.filter((each) => each !== id);
    counts = { focused: ids.length, everything: ids.length };
    return Response.json({});
  }
  if (pathname.endsWith("/notifications/unread-count")) {
    requests.push("counts");
    const answer = Response.json(counts);
    snapshotTaken();
    const hold = holdCounts;
    holdCounts = null;
    await hold;
    return answer;
  }
  if (/\/read(-all)?$/.test(pathname)) {
    const hold = holdRead;
    holdRead = null;
    await hold;
    return Response.json({ detail: "down" }, { status: readDown ? 500 : 200 });
  }
  assert.ok(pathname.endsWith("/notifications"), `unexpected request ${pathname}`);
  requests.push("list");
  if (listDown) return Response.json({ detail: "down" }, { status: 500 });
  const answer = Response.json({
    items: ids.map((id) => ({
      id,
      event_type: "finished",
      title: id,
      facts: {},
      link: null,
      focused: true,
      urgent: false,
      read_at: null,
      created_at: "2026-10-09T12:00:00Z",
    })),
    next_cursor: nextCursor,
  });
  snapshotTaken();
  const hold = holdList;
  holdList = null;
  await hold;
  return answer;
}) as typeof fetch;

const { createRoot } = await import("react-dom/client");
const { ToastContainer, toast } = await import("react-toastify");
const { cancelHeldDeletes } = await import("@/shared/ui/undo-delete");
const { useInbox } = await import("./use-inbox");

type Props = Parameters<typeof useInbox>[0];
const CLOSED: Props = { account: "a@example.test", enabled: true, open: false, tab: "focused" };
let inbox: ReturnType<typeof useInbox>;
/** Each render: the tab it asked for, and the state and items it got. */
let renders: string[] = [];
function Probe(props: Props) {
  inbox = useInbox(props);
  renders.push(`${props.tab} ${inbox.status} ${inbox.items.map((item) => item.id).join()}`.trim());
  return null;
}

let root: ReturnType<typeof createRoot>;
/** Let the pending requests finish and return the ones sent since the last call. */
async function settle() {
  await React.act(async () => {
    for (let i = 0; i < 10; i += 1) await new Promise((resolve) => setImmediate(resolve));
  });
  const sent = requests.sort();
  requests = [];
  return sent;
}
async function render(props: Partial<Props> = {}) {
  await React.act(async () => root.render(<Probe {...CLOSED} {...props} />));
  return settle();
}
async function tick() {
  await React.act(async () => mock.timers.tick(30_000));
  return settle();
}
const shown = () => inbox.items.map((item) => item.id);

let start = Date.now();
beforeEach(() => {
  mock.timers.enable({ apis: ["setInterval", "Date"], now: (start += 3_600_000) });
  requests = [];
  ids = ["one"];
  counts = { focused: 1, everything: 1 };
  listDown = false;
  afterSnapshot = null;
  holdCounts = null;
  holdRead = null;
  readDown = false;
  hidden = false;
  clearDown = false;
  clearDownAt = "";
  removed = [];
  root = createRoot(document.createElement("div"));
});
afterEach(() => {
  React.act(() => root.unmount());
  mock.timers.reset();
});
after(() => dom.window.close());

void test("a closed panel reads the list once and then polls only the counts", async () => {
  assert.deepEqual(await render(), ["counts", "list"]);
  assert.deepEqual(shown(), ["one"]);
  assert.deepEqual(await tick(), ["counts"]);
  assert.deepEqual(await tick(), ["counts"]);
});

void test("a count change reads the list at once, before the panel opens", async () => {
  await render();
  ids = ["two", "one"];
  counts = { focused: 1, everything: 2 };
  assert.deepEqual(await tick(), ["counts", "list"]);
  assert.deepEqual(shown(), ["two", "one"]);
  assert.equal(inbox.counts.everything, 2);
  assert.deepEqual(await tick(), ["counts"]);
});

void test("a change that came while the tab was hidden shows when the tab returns", async () => {
  await render();
  const flip = async (value: boolean) => {
    hidden = value;
    await React.act(async () => document.dispatchEvent(new dom.window.Event("visibilitychange")));
  };
  await flip(true);
  ids = ["two", "one"];
  counts = { focused: 2, everything: 2 };
  assert.deepEqual(await tick(), []);
  await flip(false);
  assert.deepEqual(await settle(), ["counts", "list"]);
  assert.deepEqual(shown(), ["two", "one"]);
});

void test("an open panel reads both, and the first poll after it closes too", async () => {
  await render();
  assert.deepEqual(await render({ open: true }), ["counts", "list"]);
  assert.deepEqual(await tick(), ["counts", "list"]);
  // One read here and one arrival leave the server counts as they were.
  await React.act(async () => inbox.markRead(inbox.items[0]!));
  ids = ["two"];
  assert.deepEqual(await render(), []);
  assert.deepEqual(await tick(), ["counts", "list"]);
  assert.deepEqual(shown(), ["two"]);
  assert.deepEqual(await tick(), ["counts"]);
});

void test("an item that arrives between the first two answers is in the list", async () => {
  afterSnapshot = () => {
    ids = ["two", "one"];
    counts = { focused: 2, everything: 2 };
  };
  await render();
  await tick();
  assert.deepEqual(shown(), ["two", "one"]);
});

void test("a closed poll that answers after the panel opened does not count as read", async () => {
  await render();
  let release = () => {};
  holdCounts = new Promise((resolve) => (release = resolve));
  assert.deepEqual(await tick(), ["counts"]);
  await render({ open: true });
  release();
  await settle();
  await render();
  // One read and one arrival leave the server counts as they were.
  ids = ["two"];
  assert.deepEqual(await tick(), ["counts", "list"]);
  assert.deepEqual(shown(), ["two"]);
});

void test("a slow list answer does not replace a newer list", async () => {
  let release = () => {};
  holdList = new Promise((resolve) => (release = resolve));
  await render();
  ids = ["two", "one"];
  counts = { focused: 2, everything: 2 };
  assert.deepEqual(await tick(), ["counts", "list"]);
  release();
  await settle();
  assert.deepEqual(shown(), ["two", "one"]);
});

void test("a slow list answer does not cancel the retry of a newer failed read", async () => {
  let release = () => {};
  holdList = new Promise((resolve) => (release = resolve));
  await render();
  ids = ["two", "one"];
  counts = { focused: 2, everything: 2 };
  listDown = true;
  assert.deepEqual(await tick(), ["counts", "list"]);
  listDown = false;
  release();
  await settle();
  assert.deepEqual(await tick(), ["counts", "list"]);
  assert.deepEqual(shown(), ["two", "one"]);
});

void test("a failed list read is repaired by the next poll", async () => {
  listDown = true;
  await render();
  assert.equal(inbox.status, "error");
  listDown = false;
  assert.deepEqual(await tick(), ["counts", "list"]);
  assert.equal(inbox.status, "ready");

  ids = ["two", "one"];
  counts = { focused: 2, everything: 2 };
  listDown = true;
  await tick();
  assert.deepEqual(shown(), ["one"]);
  listDown = false;
  assert.deepEqual(await tick(), ["counts", "list"]);
  assert.deepEqual(shown(), ["two", "one"]);
  assert.deepEqual(await tick(), ["counts"]);
});

void test("a next page that fails says so, and a new try loads it", async () => {
  nextCursor = "next";
  try {
    await render();
    assert.equal(inbox.hasMore, true);
    listDown = true;
    await React.act(async () => inbox.loadMore());
    await settle();
    assert.equal(inbox.loadMoreFailed, true);
    assert.equal(inbox.loadingMore, false);

    listDown = false;
    ids = ["two"];
    nextCursor = null;
    await React.act(async () => inbox.loadMore());
    await settle();
    assert.equal(inbox.loadMoreFailed, false);
    assert.deepEqual(shown(), ["one", "two"]);
  } finally {
    nextCursor = null;
  }
});

void test("the first read has a start, and a poll or an error has none", async () => {
  let release = () => {};
  holdList = new Promise((resolve) => (release = resolve));
  await render();
  assert.equal(inbox.loadingSince, start);
  release();
  await settle();
  assert.equal(inbox.loadingSince, null);
  await tick();
  assert.equal(inbox.loadingSince, null);

  listDown = true;
  await render({ account: "b@example.test" });
  assert.equal(inbox.status, "error");
  assert.equal(inbox.loadingSince, null);
});

/** Show the messages next to the inbox, press "Clear all", and give the message back. */
async function clear() {
  const host = document.createElement("div");
  document.body.append(host);
  const messages = createRoot(host);
  toast.dismiss();
  await React.act(async () => messages.render(<ToastContainer />));
  const press = async () => {
    const button = document.createElement("button");
    await React.act(async () =>
      inbox.clearAll({
        detail: 1,
        currentTarget: button,
      } as unknown as React.MouseEvent<HTMLElement>),
    );
    return settle();
  };
  const message = () => host.querySelector<HTMLElement>('.Toastify__toast[data-in="true"]')!;
  await press();
  return {
    undo: () => React.act(async () => message().querySelector("button")!.click()),
    timeEnds: async () => {
      await React.act(async () => {
        for (let i = 0; i < 40; i += 1) mock.timers.tick(200);
      });
      await settle();
    },
    error: () => host.querySelector(".Toastify__toast--error")?.textContent,
    end: async () => {
      await React.act(async () => {
        cancelHeldDeletes();
        toast.dismiss();
      });
      await React.act(async () => messages.unmount());
      host.remove();
    },
  };
}

void test("Clear all empties the list at once, and Undo brings it back with its count", async () => {
  ids = ["two", "one"];
  counts = { focused: 2, everything: 2 };
  await render({ open: true });
  const cleared = await clear();
  try {
    assert.deepEqual(shown(), []);
    assert.deepEqual(inbox.counts, { focused: 0, everything: 0 });
    // A poll in the undo time still gets the items from the server.
    await tick();
    assert.deepEqual(shown(), []);
    assert.deepEqual(removed, []);
    await cleared.undo();
    assert.deepEqual(shown(), ["two", "one"]);
    assert.deepEqual(inbox.counts, { focused: 2, everything: 2 });
  } finally {
    await cleared.end();
  }
});

void test("when the message closes, one request clears the tab", async () => {
  ids = ["two", "one"];
  counts = { focused: 2, everything: 2 };
  await render({ open: true });
  const cleared = await clear();
  try {
    await cleared.timeEnds();
    assert.deepEqual(removed, ["all"]);
    assert.deepEqual(shown(), []);
    assert.deepEqual(inbox.counts, { focused: 0, everything: 0 });
  } finally {
    await cleared.end();
  }
});

void test("a notification that comes in the undo time stays, on screen and on the server", async () => {
  ids = ["two", "one"];
  counts = { focused: 2, everything: 2 };
  await render({ open: true });
  const cleared = await clear();
  try {
    ids = ["new", "two", "one"];
    counts = { focused: 3, everything: 3 };
    await tick();
    assert.deepEqual(shown(), ["new"]);
    assert.deepEqual(inbox.counts, { focused: 1, everything: 1 });
    await cleared.timeEnds();
    assert.deepEqual(removed, ["two", "one"]);
    assert.deepEqual(shown(), ["new"]);
    assert.deepEqual(inbox.counts, { focused: 1, everything: 1 });
  } finally {
    await cleared.end();
  }
});

void test("a notification that the page never saw stays too", async () => {
  await render({ open: true });
  const cleared = await clear();
  try {
    ids = ["unseen", "one"];
    counts = { focused: 2, everything: 2 };
    await cleared.timeEnds();
    assert.deepEqual(removed, ["one"]);
    assert.deepEqual(inbox.counts, { focused: 1, everything: 1 });
  } finally {
    await cleared.end();
  }
});

void test("a refused clear puts the list back with an error", async () => {
  await render({ open: true });
  const cleared = await clear();
  try {
    clearDown = true;
    await cleared.timeEnds();
    assert.deepEqual(shown(), ["one"]);
    assert.deepEqual(inbox.counts, { focused: 1, everything: 1 });
    assert.ok(cleared.error());
  } finally {
    await cleared.end();
  }
});

void test("a clear that fails half way shows what the server still has", async () => {
  ids = ["three", "two", "one"];
  counts = { focused: 3, everything: 3 };
  await render({ open: true });
  const cleared = await clear();
  try {
    ids = ["new", ...ids];
    counts = { focused: 4, everything: 4 };
    clearDownAt = "two";
    await cleared.timeEnds();
    assert.deepEqual(removed, ["three"]);
    assert.ok(cleared.error());
    assert.deepEqual(shown(), ["new", "two", "one"]);
    assert.deepEqual(inbox.counts, { focused: 3, everything: 3 });
  } finally {
    await cleared.end();
  }
});

void test("another account takes the clear back", async () => {
  await render({ open: true });
  const cleared = await clear();
  try {
    await render({ open: true, account: "b@example.test" });
    assert.deepEqual(shown(), ["one"]);
    assert.deepEqual(removed, []);
  } finally {
    await cleared.end();
  }
});

void test("another tab or another account starts over, also with equal counts", async () => {
  await render();
  assert.deepEqual(await render({ tab: "everything" }), ["counts", "list"]);
  ids = ["theirs"];
  assert.deepEqual(await render({ tab: "everything", account: "b@example.test" }), [
    "counts",
    "list",
  ]);
  assert.deepEqual(shown(), ["theirs"]);
});

void test("no render shows the items of the last tab as the ready list of the new one", async () => {
  await render();
  assert.equal(renders.at(-1), "focused ready one");
  renders = [];
  ids = ["two"];
  await render({ tab: "everything" });
  assert.equal(renders.at(-1), "everything ready two");
  assert.deepEqual([...new Set(renders)], ["everything loading", "everything ready two"]);
});

const unread = () => inbox.items.filter((item) => !item.read_at).map((item) => item.id);

void test("a refused read puts back the dot and the count of only that item", async () => {
  ids = ["one", "two"];
  counts = { focused: 2, everything: 2 };
  await render({ open: true });
  readDown = true;
  let answer = () => {};
  holdRead = new Promise((resolve) => (answer = resolve));
  await React.act(async () => inbox.markRead(inbox.items[0]!));
  assert.deepEqual(unread(), ["two"]);
  assert.equal(inbox.counts.everything, 1);
  await React.act(async () => answer());
  await settle();
  assert.deepEqual(unread(), ["one", "two"]);
  assert.equal(inbox.counts.everything, 2);
});

void test("a refused Mark all as read puts back the dots and the counts", async () => {
  ids = ["one", "two"];
  counts = { focused: 2, everything: 2 };
  await render({ open: true });
  readDown = true;
  await React.act(async () => inbox.markAllRead());
  await settle();
  assert.deepEqual(unread(), ["one", "two"]);
  assert.equal(inbox.counts.everything, 2);
});

void test("a refused Mark all as read keeps the cleared items out of the count", async () => {
  await render({ open: true });
  const cleared = await clear();
  try {
    readDown = true;
    await React.act(async () => inbox.markAllRead());
    await settle();
    assert.deepEqual(inbox.counts, { focused: 0, everything: 0 });
    await cleared.undo();
    assert.deepEqual(inbox.counts, { focused: 1, everything: 1 });
  } finally {
    await cleared.end();
  }
});

void test("a refused press does not undo a later Mark all as read that worked", async () => {
  ids = ["two", "one"];
  counts = { focused: 1, everything: 2 };
  await render({ open: true, tab: "everything" });
  const cleared = await clear();
  try {
    let refuse = () => {};
    holdRead = new Promise((resolve) => (refuse = resolve));
    await render({ open: true, tab: "focused" });
    await React.act(async () => inbox.markAllRead());
    await render({ open: true, tab: "everything" });
    // The server marks all read, and then three items come.
    counts = { focused: 3, everything: 3 };
    await React.act(async () => inbox.markAllRead());
    await settle();
    readDown = true;
    refuse();
    await settle();
    await render({ open: true, tab: "everything" });
    assert.deepEqual(inbox.counts, { focused: 3, everything: 3 });
  } finally {
    await cleared.end();
  }
});

for (const refused of [true, false]) {
  void test(`a clear while Mark all as read waits keeps the bell at 0: ${refused ? "refused" : "saved"}`, async () => {
    ids = ["two", "one"];
    counts = { focused: 2, everything: 2 };
    await render({ open: true });
    let answer = () => {};
    holdRead = new Promise((resolve) => (answer = resolve));
    await React.act(async () => inbox.markAllRead());
    const cleared = await clear();
    try {
      readDown = refused;
      if (!refused) counts = { focused: 0, everything: 0 };
      answer();
      await settle();
      assert.deepEqual(inbox.counts, { focused: 0, everything: 0 });
      // An item that comes later counts.
      counts = { focused: counts.focused + 1, everything: counts.everything + 1 };
      await tick();
      assert.deepEqual(inbox.counts, { focused: 1, everything: 1 });
    } finally {
      await cleared.end();
    }
  });
}

void test("a list read from before the save that answers last does not bring the dot back", async () => {
  await render({ open: true });
  let list = () => {};
  holdList = new Promise((resolve) => (list = resolve));
  await tick();
  await React.act(async () => inbox.markRead(inbox.items[0]!));
  await settle();
  await React.act(async () => list());
  await settle();
  assert.deepEqual(unread(), []);
});

void test("a list answer during the save keeps the item read", async () => {
  await render({ open: true });
  let answer = () => {};
  holdRead = new Promise((resolve) => (answer = resolve));
  await React.act(async () => inbox.markRead(inbox.items[0]!));
  await tick();
  assert.deepEqual(unread(), []);
  await React.act(async () => answer());
  await settle();
  assert.deepEqual(unread(), []);
});

for (const action of ["markRead", "markAllRead"] as const) {
  void test(`${action} that ends after a tab change keeps the first list of the new tab`, async () => {
    await render({ open: true });
    let answer = () => {};
    holdRead = new Promise((resolve) => (answer = resolve));
    await React.act(async () =>
      action === "markRead" ? inbox.markRead(inbox.items[0]!) : inbox.markAllRead(),
    );
    let list = () => {};
    holdList = new Promise((resolve) => (list = resolve));
    await render({ open: true, tab: "everything" });
    assert.equal(inbox.status, "loading");
    await React.act(async () => answer());
    await settle();
    await React.act(async () => list());
    await settle();
    assert.equal(inbox.status, "ready");
    assert.deepEqual(shown(), ["one"]);
  });
}

void test("a failed page keeps the same loadMore, so the sentinel does not ask again at once", async () => {
  ids = ["a"];
  nextCursor = "page-2";
  try {
    await render({ open: true });
    const { loadMore } = inbox;
    listDown = true;
    await React.act(async () => loadMore());
    assert.deepEqual(await settle(), ["list"]);
    assert.equal(inbox.loadMore, loadMore);
    assert.equal(inbox.loadingMore, false);
    listDown = false;
    nextCursor = null;
    ids = ["b"];
    await React.act(async () => inbox.loadMore());
    assert.deepEqual(await settle(), ["list"]);
    assert.deepEqual(shown(), ["a", "b"]);
  } finally {
    listDown = false;
    nextCursor = null;
  }
});
