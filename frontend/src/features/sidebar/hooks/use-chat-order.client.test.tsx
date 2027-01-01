/*
 * The manual chat order with the engine: a fake backend answers the calls.
 * use-chat-order.render.test.ts runs this through jiti.
 */
import assert from "node:assert/strict";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import type { ChatOrderKeys, ChatSummary } from "@/features/local-engine/types";

const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "https://example.test/" });
/** The keys that the fake engine gave since its last list. */
let given: Record<string, string> = {};
/**
 * The answer of the fake engine, and its new keys: as T3, a new key for the one moved chat, and new keys for
 * all chats when the call names no single chat.
 */
function keysOf(ids: string[], moved?: string[]): ChatOrderKeys {
  const now = new Map(knownEngineChats().map((chat) => [chat.id, given[chat.id] ?? chat.orderKey]));
  const keyed = ids.filter((id) => typeof now.get(id) === "string");
  const rewritten = moved === undefined || moved.length > 1;
  const at = keyed.indexOf(moved?.[0] ?? "");
  if (rewritten) keyed.forEach((id, index) => (given[id] = `k${index}`));
  else if (at === 0) given[keyed[0]!] = `!${now.get(keyed[1]!)}`;
  else if (at > 0) given[keyed[at]!] = `${now.get(keyed[at - 1]!)}+`;
  return { keys: Object.fromEntries(keyed.map((id) => [id, given[id] ?? now.get(id)!])), rewritten };
}
/** What the fake server does with a delete of a chat. */
let serverDeletes = true;
type Answer = boolean | "no answer" | ChatOrderKeys;
/** Each `organise` call, and the answer that the test gives to it. */
const calls: Array<{ method: string; ids: string[]; moved?: string[]; answer: (ok: Answer) => void }> = [];
Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  localStorage: dom.window.localStorage,
  customElements: dom.window.customElements,
  HTMLElement: dom.window.HTMLElement,
  MutationObserver: dom.window.MutationObserver,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  IS_REACT_ACT_ENVIRONMENT: true,
  fetch: (url: string, init?: RequestInit) => {
    const method = /organise\/(\w+)/.exec(String(url))?.[1];
    if (init?.method === "DELETE") return Promise.resolve(new Response(null, { status: serverDeletes ? 204 : 500 }));
    if (!method) return Promise.resolve(new Response("{}", { status: 404 }));
    return new Promise((resolve) => {
      const [ids, moved] = (JSON.parse(String(init?.body)) as { args: [string[], string[]?] }).args;
      calls.push({
        method,
        ids,
        moved,
        answer: (ok) =>
          resolve(
            ok === "no answer"
              ? Response.json({ code: "disconnected", message: "x", reason: "off" }, { status: 503 })
              : new Response(JSON.stringify(ok ? { result: ok === true ? keysOf(ids, moved) : ok } : { code: "refused", message: "x" }), {
                  status: ok ? 200 : 409,
                }),
          ),
      });
    });
  },
});

const { createRoot } = await import("react-dom/client");
const { knownEngineChats, noteEngineChat } = await import("@/features/local-engine/chats");
const { deleteConversation } = await import("@/features/agent-panel/lib/conversation-api");
const { useChatOrder } = await import("./use-chat-order");

after(() => dom.window.close());

const ORDER = "app.sidebar.chats.order";
const COPIED = "app.sidebar.chats.order_in_engine";
const UNSENT = "app.sidebar.chats.order_unsent";
const PLACES = "app.sidebar.chats.order_places";
const PINNED = "app.sidebar.chats.order_pinned";
const SAVED = "skynet.engine.chats";
const CHANGED = "skynet:conversations-changed";
/** A new list of the engine, with a new key for one chat. */
const place = (id: string, orderKey: string | null, more: Partial<ChatSummary> = {}) => {
  given = {};
  noteEngineChat({ id, title: id, pinned: false, archived: false, orderKey, ...more } as ChatSummary);
};

let view: ReturnType<typeof useChatOrder>;
const NO_ROWS: Parameters<typeof useChatOrder>[0] = [];
function Harness({ rows = NO_ROWS }: { rows?: typeof NO_ROWS }) {
  view = useChatOrder(rows);
  return null;
}

async function mounted(stored: string[], copied: boolean, body: () => Promise<void>, rows = NO_ROWS): Promise<void> {
  calls.length = 0;
  given = {};
  // The same order is a restart, which keeps the places.
  if (window.localStorage.getItem(ORDER) !== JSON.stringify(stored))
    for (const key of [PLACES, PINNED]) window.localStorage.removeItem(key);
  window.localStorage.setItem(ORDER, JSON.stringify(stored));
  if (copied) window.localStorage.setItem(COPIED, "1");
  else window.localStorage.removeItem(COPIED);
  const root = createRoot(document.createElement("div"));
  await React.act(async () => root.render(<Harness rows={rows} />));
  try {
    await body();
  } finally {
    await React.act(async () => root.unmount());
  }
}
const answer = (index: number, ok: Answer = true) => React.act(async () => calls[index]!.answer(ok));
const stored = () => JSON.parse(window.localStorage.getItem(ORDER)!) as string[];

// These tests come first: the engine is off only until its first list comes.
for (const ok of [true, false, "no answer"] as const)
  void test(`a late answer (${ok}) to a move does not go over a newer move with the engine off`, async () => {
    const chat = (id: string, orderKey: string) => ({ id, title: id, pinned: false, archived: false, orderKey });
    window.localStorage.setItem(SAVED, JSON.stringify([chat("a", "1"), chat("b", "2")]));
    window.localStorage.removeItem(UNSENT);
    await mounted(["a", "web", "b"], true, async () => {
      await React.act(async () => view.changeOrder(["web", "a", "b"], "web"));
      await React.act(async () => {
        window.localStorage.removeItem(SAVED);
        window.dispatchEvent(new dom.window.Event(CHANGED));
      });
      await React.act(async () => view.changeOrder(["web", "b", "a"], "b"));
      assert.deepEqual(view.order, ["web", "b", "a"]);
      await answer(0, ok);
      assert.deepEqual(view.order, ["web", "b", "a"]);
      assert.deepEqual(stored(), ["web", "b", "a"]);
      assert.ok(window.localStorage.getItem(UNSENT));
    });
  });

// No list of the engine came yet.
void test("a move with the engine off goes to the engine when it answers, and shows until then", async () => {
  await mounted(["web", "a", "b"], true, async () => {
    await React.act(async () => view.changeOrder(["b", "web", "a"], "b"));
    assert.equal(calls.length, 0);
    await React.act(async () => {
      place("a", "1");
      place("b", "2");
    });
    assert.deepEqual(view.order, ["b", "web", "a"]);
    assert.deepEqual(calls.at(-1)?.ids, ["b", "a"]);
    assert.ok(calls.every(({ method }) => method === "setOrder"));
    for (let index = 0; index < calls.length; index += 1) await answer(index);
    assert.equal(window.localStorage.getItem(UNSENT), null);
    assert.deepEqual(view.order, ["b", "web", "a"]);
    // From here the engine's order counts again.
    await React.act(async () => place("a", "0"));
    assert.deepEqual(view.order, ["a", "b", "web"]);
    await React.act(async () => place("a", "1"));
  });
});

void test("a move that gets no answer stays here, also after a restart, and goes with the next list", async () => {
  await mounted(["web", "a", "b"], true, async () => {
    await React.act(async () => view.changeOrder(["web", "b", "a"], "b"));
    await answer(0, "no answer");
    assert.deepEqual(view.order, ["web", "b", "a"]);
    assert.deepEqual(stored(), ["web", "b", "a"]);
  });
  await mounted(stored(), true, async () => {
    assert.deepEqual(view.order, ["web", "b", "a"]);
    await answer(0, "no answer");
    await React.act(async () => place("b", "20"));
    assert.deepEqual(calls.map(({ method, ids }) => [method, ids]), [["setOrder", ["b", "a"]], ["setOrder", ["b", "a"]]]);
    // A newer move during the call: the answer to the older one does not end it.
    await React.act(async () => view.changeOrder(["a", "web", "b"], "a"));
    await answer(1);
    assert.deepEqual(view.order, ["a", "web", "b"]);
    await answer(2, "no answer");
    assert.ok(window.localStorage.getItem(UNSENT));
    await React.act(async () => place("b", "2"));
    await answer(3, false);
    assert.equal(window.localStorage.getItem(UNSENT), null);
    assert.deepEqual(view.order, ["a", "web", "b"]);
  });
});

void test("a saved move stays when the move after it fails", async () => {
  await mounted(["web", "a", "b"], true, async () => {
    await React.act(async () => view.changeOrder(["web", "b", "a"], "b"));
    await React.act(async () => view.changeOrder(["b", "web", "a"], "b"));
    await answer(0);
    assert.deepEqual(view.order, ["b", "web", "a"]);
    await answer(1, false);
    assert.deepEqual(view.order, ["web", "b", "a"]);
    assert.deepEqual(stored(), ["web", "b", "a"]);
  });
});

void test("the engine's order shows, and a web chat stays under the chat above it in this browser", async () => {
  await mounted(["b", "web", "a"], true, async () => {
    assert.deepEqual(view.order, ["a", "b", "web"]);
    await React.act(async () => place("a", "3"));
    assert.deepEqual(view.order, ["b", "web", "a"]);
    await React.act(async () => place("a", "1"));
  });
});

void test("a move goes to the engine, and stays on screen until the engine's list has it", async () => {
  await mounted(["web", "a", "b"], true, async () => {
    await React.act(async () => view.changeOrder(["b", "web", "a"], "b"));
    assert.deepEqual(calls.map(({ method, ids }) => [method, ids]), [["setOrder", ["b", "a"]]]);
    assert.deepEqual(view.order, ["b", "web", "a"]);
    await answer(0);
    assert.deepEqual(view.order, ["b", "web", "a"]);
    assert.deepEqual(stored(), ["b", "web", "a"]);
    await React.act(async () => place("b", "0"));
    assert.deepEqual(view.order, ["b", "web", "a"]);
    await React.act(async () => place("b", "2"));
  });
});

void test("a move that the engine refuses goes back; an older answer does not undo a newer move", async () => {
  await mounted(["a", "b", "web"], true, async () => {
    await React.act(async () => view.changeOrder(["b", "a", "web"], "b"));
    await answer(0, false);
    assert.deepEqual(view.order, ["a", "b", "web"]);
    assert.deepEqual(stored(), ["a", "b", "web"]);
    await React.act(async () => view.changeOrder(["b", "a", "web"], "b"));
    await React.act(async () => view.changeOrder(["web", "b", "a"], "web"));
    await answer(1, false);
    assert.deepEqual(view.order, ["web", "b", "a"]);
    await answer(2);
    assert.deepEqual(stored(), ["web", "b", "a"]);
  });
});

void test("the order from before the engine kept one goes to it one time, and shows until then", async () => {
  await mounted(["b", "web", "a"], false, async () => {
    assert.deepEqual(calls.map(({ method, ids }) => [method, ids]), [["adoptOrder", ["b", "a"]]]);
    assert.deepEqual(view.order, ["b", "web", "a"]);
    await answer(0, false);
    assert.equal(window.localStorage.getItem(COPIED), null);
    // The next list of the engine tries again.
    await React.act(async () => place("b", "20"));
    await answer(1);
    assert.equal(window.localStorage.getItem(COPIED), "1");
    await React.act(async () => place("b", "0"));
    assert.deepEqual(view.order, ["b", "web", "a"]);
    assert.equal(calls.length, 2);
    await React.act(async () => place("b", "2"));
  });
});

void test("a move after a failed copy of the old order takes the whole order to the engine", async () => {
  await mounted(["b", "web", "a", "c"], false, async () => {
    await React.act(async () => place("c", "3"));
    await answer(0, false);
    await React.act(async () => view.changeOrder(["b", "web", "c", "a"], "c"));
    const move = calls.findIndex(({ method }) => method === "setOrder");
    assert.deepEqual([calls[move]!.ids, calls[move]!.moved], [["b", "c", "a"], undefined]);
    await answer(move);
    assert.equal(window.localStorage.getItem(COPIED), "1");
  });
});

for (const saved of [true, false])
  void test(`a move during the copy of the old order waits for its answer; the engine ${saved ? "saved" : "refused"} the copy`, async () => {
    await mounted(["b", "web", "a", "c"], false, async () => {
      await React.act(async () => view.changeOrder(["b", "web", "c", "a"], "c"));
      assert.deepEqual(view.order, ["b", "web", "c", "a"]);
      // Together, the engine could put the old order over the move.
      assert.deepEqual(calls.map(({ method }) => method), ["adoptOrder"]);
      await answer(0, saved);
      assert.deepEqual(calls.map(({ method, ids, moved }) => [method, ids, moved]).slice(1), [
        ["setOrder", ["b", "c", "a"], saved ? ["c"] : undefined],
      ]);
      await answer(1);
      assert.deepEqual(view.order, ["b", "web", "c", "a"]);
      assert.deepEqual(stored(), ["b", "web", "c", "a"]);
      assert.equal(window.localStorage.getItem(COPIED), "1");
      // The engine has the whole order, so the next move names only its own chats.
      await React.act(async () => view.changeOrder(["c", "b", "web", "a"], "c"));
      assert.deepEqual([calls[2]!.ids, calls[2]!.moved], [["c", "b", "a"], ["c"]]);
      await answer(2);
    });
  });

void test("a copy of the old order that waits behind a move does not go after it", async () => {
  await mounted(["b", "web", "a", "c"], false, async () => {
    await answer(0, false);
    await React.act(async () => view.changeOrder(["b", "web", "c", "a"], "c"));
    // A new list of the engine tries the copy again while the move is open.
    await React.act(async () => place("c", "30"));
    await answer(1);
    assert.deepEqual(calls.map(({ method }) => method), ["adoptOrder", "setOrder"]);
    await React.act(async () => place("c", null));
  });
});

void test("the chats of a refused move go with the move that waits behind it", async () => {
  await mounted(["a", "b", "web"], true, async () => {
    await React.act(async () => view.changeOrder(["b", "a", "web"], "b"));
    await React.act(async () => view.changeOrder(["web", "b", "a"], "web"));
    await React.act(async () => view.changeOrder(["b", "web", "a"], "b"));
    await answer(0, false);
    assert.deepEqual([calls[1]!.ids, calls[1]!.moved], [["b", "a"], ["b"]]);
    await answer(1, false);
    assert.deepEqual([calls[2]!.ids, calls[2]!.moved], [["b", "a"], ["b"]]);
    await answer(2);
    assert.deepEqual(stored(), ["b", "web", "a"]);
    // The engine has them now, so a later move does not name them again.
    await React.act(async () => view.changeOrder(["web", "b", "a"], "web"));
    assert.deepEqual(calls[3]!.moved, []);
    await answer(3);
  });
});

/** Two windows of one browser: one storage, and only the other window hears of a change. */
async function twoWindows(
  start: string[],
  body: (
    windows: Array<() => ReturnType<typeof useChatOrder>>,
    heard: () => Promise<void>,
    /** Sets the web chats of one window, or of both. */
    setRows: (rows: typeof NO_ROWS, only?: number) => Promise<void>,
  ) => Promise<void>,
  rows = NO_ROWS,
): Promise<void> {
  calls.length = 0;
  given = {};
  window.localStorage.setItem(ORDER, JSON.stringify(start));
  for (const key of [PLACES, PINNED, UNSENT]) window.localStorage.removeItem(key);
  window.localStorage.setItem(COPIED, "1");
  const views: Array<ReturnType<typeof useChatOrder>> = [];
  const Window = ({ rows, show }: { rows: typeof NO_ROWS; show: (view: ReturnType<typeof useChatOrder>) => void }) => {
    show(useChatOrder(rows));
    return null;
  };
  const roots = [0, 1].map(() => createRoot(document.createElement("div")));
  const setRows = (rows: typeof NO_ROWS, only?: number) =>
    React.act(async () =>
      roots.forEach((root, index) => {
        if (only === undefined || only === index) root.render(<Window rows={rows} show={(view) => void (views[index] = view)} />);
      }),
    );
  await setRows(rows);
  const heard = () =>
    React.act(async () => void window.dispatchEvent(new dom.window.StorageEvent("storage", { key: ORDER })));
  try {
    await body([() => views[0]!, () => views[1]!], heard, setRows);
  } finally {
    await React.act(async () => roots.forEach((root) => root.unmount()));
  }
}

// "a" and "b" are chats of the engine, the others are web chats.
const START = ["a", "b", "w1", "w2", "w3"];
const MOVES: Array<[ids: string[], movedId: string]> = [
  [["w3", "a", "b", "w1", "w2"], "w3"],
  [["a", "b", "w2", "w1", "w3"], "w2"],
];
const BOTH = ["w3", "a", "b", "w2", "w1"];

for (const [first, second] of [[0, 1], [1, 0]] as const) {
  const name = first === 0 ? "first window first" : "second window first";
  void test(`two windows each save a move, ${name}: both stay, and both windows show them`, async () => {
    await twoWindows(START, async (windows, heard) => {
      await React.act(async () => windows[first]!().changeOrder(...MOVES[first]!));
      await answer(0);
      // The other window did not hear of the first move before its own.
      await React.act(async () => windows[second]!().changeOrder(...MOVES[second]!));
      await answer(1);
      assert.deepEqual(stored(), BOTH);
      await heard();
      assert.deepEqual(windows.map((read) => read().order), [BOTH, BOTH]);
    });
  });

  void test(`two windows wait for the engine at once, ${name} to get its answer: both moves stay`, async () => {
    await twoWindows(START, async (windows, heard) => {
      await React.act(async () => windows[0]!().changeOrder(...MOVES[0]!));
      await React.act(async () => windows[1]!().changeOrder(...MOVES[1]!));
      await answer(first);
      await heard();
      await answer(second);
      await heard();
      assert.deepEqual(stored(), BOTH);
      assert.deepEqual(windows.map((read) => read().order), [BOTH, BOTH]);
    });
  });
}

void test("the engine hears which chats moved, and gets the whole list while a move waits here", async () => {
  await mounted(["a", "b", "web"], true, async () => {
    await React.act(async () => view.changeOrder(["a", "web", "b"], "web"));
    await React.act(async () => view.changeOrder(["b", "a", "web"], "b"));
    await answer(0);
    // Only the web chat moved, and the engine does not know it.
    assert.deepEqual([calls[0]!.ids, calls[0]!.moved], [["a", "b"], []]);
    assert.deepEqual([calls[1]!.ids, calls[1]!.moved], [["b", "a"], ["b"]]);
    await answer(1, "no answer");
    await React.act(async () => view.changeOrder(["web", "b", "a"], "web"));
    assert.deepEqual([calls.at(-1)!.ids, calls.at(-1)!.moved], [["b", "a"], undefined]);
    for (let index = 2; index < calls.length; index += 1) await answer(index);
  });
});

/** Answers each open call, and each call that an answer brings. */
async function answerAll(from: number): Promise<void> {
  for (let index = from; index < calls.length; index += 1) await answer(index);
}

void test("a move of one window that the engine did not get stays when another window moves a chat", async () => {
  await React.act(async () => place("c", "3"));
  await twoWindows(["a", "b", "c"], async (windows, heard) => {
    await React.act(async () => windows[0]!().changeOrder(["c", "a", "b"], "c"));
    await answer(0, "no answer");
    await heard();
    assert.deepEqual(windows.map((read) => read().order), [["c", "a", "b"], ["c", "a", "b"]]);
    for (let index = 1; index < calls.length; index += 1) await answer(index, "no answer");
    const next = calls.length;
    await React.act(async () => windows[1]!().changeOrder(["c", "b", "a"], "b"));
    assert.deepEqual([calls[next]!.ids, calls[next]!.moved], [["c", "b", "a"], undefined]);
    await answerAll(next);
    await heard();
    assert.deepEqual(stored(), ["c", "b", "a"]);
    assert.equal(window.localStorage.getItem(UNSENT), null);
    // The engine's next list has both moves.
    await React.act(async () => {
      place("c", "0");
      place("b", "05");
    });
    assert.deepEqual(windows.map((read) => read().order), [["c", "b", "a"], ["c", "b", "a"]]);
    await React.act(async () => {
      place("b", "2");
      place("c", "3");
    });
  });
});

void test("a saved move of one window does not end the wait of a move that another window could not send", async () => {
  await twoWindows(["a", "b", "c"], async (windows, heard) => {
    await React.act(async () => windows[0]!().changeOrder(["c", "a", "b"], "c"));
    await React.act(async () => windows[1]!().changeOrder(["b", "a", "c"], "b"));
    await answer(0, "no answer");
    // Only the moved chat of the second window went to the engine.
    assert.deepEqual(calls[1]!.moved, ["b"]);
    await answer(1);
    assert.ok(window.localStorage.getItem(UNSENT));
    await answerAll(2);
    await heard();
    await answerAll(2);
    const both = stored();
    assert.deepEqual([...both].sort(), ["a", "b", "c"]);
    assert.ok(both.indexOf("c") < both.indexOf("a") && both.indexOf("b") < both.indexOf("a"));
    assert.deepEqual([calls.at(-1)!.ids, calls.at(-1)!.moved], [both, undefined]);
    assert.equal(window.localStorage.getItem(UNSENT), null);
  });
  await React.act(async () => place("c", null));
});

for (const { theirs, sent, shown } of [
  // The move does not have the chat "x", so "x" keeps its key, which is the first.
  { theirs: ["a", "web", "b"], sent: ["a", "b"], shown: ["x", "a", "web", "b"] },
  // The copied order does not have the chat "x".
  { theirs: ["b", "web", "a", "x"], sent: ["b", "a", "x"], shown: ["b", "web", "a", "x"] },
])
  void test(`a move with the engine off during the copy of the old order goes after it: ${theirs.join()}`, async () => {
    await React.act(async () => place("x", "0"));
    await mounted(["b", "web", "a"], false, async () => {
      assert.equal(calls[0]!.method, "adoptOrder");
      // Another window of this browser made the move with the engine off.
      window.localStorage.setItem(ORDER, JSON.stringify(theirs));
      window.localStorage.setItem(UNSENT, "theirs");
      await answer(0);
      assert.deepEqual([calls[1]!.method, calls[1]!.ids, calls[1]!.moved], ["setOrder", sent, undefined]);
      await answer(1);
      assert.equal(window.localStorage.getItem(UNSENT), null);
      assert.deepEqual(view.order, shown);
    });
    await React.act(async () => place("x", null));
  });

void test("a move of another window during the resend goes to the engine too", async () => {
  window.localStorage.setItem(UNSENT, "1");
  await mounted(["b", "web", "a"], true, async () => {
    assert.deepEqual(calls[0]!.ids, ["b", "a"]);
    window.localStorage.setItem(ORDER, JSON.stringify(["a", "web", "b"]));
    window.localStorage.setItem(UNSENT, "theirs");
    await answer(0);
    assert.ok(window.localStorage.getItem(UNSENT));
    assert.deepEqual(calls[1]!.ids, ["a", "b"]);
    await answer(1);
    assert.equal(window.localStorage.getItem(UNSENT), null);
    assert.deepEqual(stored(), ["a", "web", "b"]);
  });
});

/** One lock for all windows, as the browser gives it: the work of one caller after the other. */
async function withLocks(body: () => Promise<void>): Promise<void> {
  let last: Promise<unknown> = Promise.resolve();
  const request = (_name: string, work: () => Promise<void>) => (last = last.then(work));
  Object.defineProperty(navigator, "locks", { value: { request }, configurable: true });
  try {
    await body();
  } finally {
    Object.defineProperty(navigator, "locks", { value: undefined, configurable: true });
  }
}
Object.defineProperty(navigator, "locks", { value: undefined, configurable: true });

for (const locks of [true, false])
  void test(`a resend does not end the mark of a newer move of another window, ${locks ? "with" : "without"} locks`, async () => {
    const body = () =>
      twoWindows(["a", "b"], async (windows, heard) => {
        await React.act(async () => windows[0]!().changeOrder(["b", "a"], "b"));
        await answer(0, "no answer");
        // The resend of the first window is open. Its list does not have the chat "x".
        assert.deepEqual(calls[1]!.ids, ["b", "a"]);
        await React.act(async () => place("x", "0"));
        await React.act(async () => windows[1]!().changeOrder(["a", "b", "x"], "x"));
        assert.equal(calls.length, locks ? 2 : 3);
        if (locks) await answer(1);
        await answer(2, "no answer");
        if (!locks) await answer(1);
        assert.ok(window.localStorage.getItem(UNSENT));
        // "x" goes after "b", the chat before it in the move.
        await heard();
        const open = locks ? 3 : calls.length - 1;
        await answerAll(open);
        assert.deepEqual(stored(), ["b", "x", "a"]);
        assert.deepEqual(calls.at(-1)!.ids, ["b", "x", "a"]);
        assert.equal(window.localStorage.getItem(UNSENT), null);
      });
    await (locks ? withLocks(body) : body());
    await React.act(async () => place("x", null));
  });

void test("the calls of two windows do not overlap, so an unsent list has the saved move of the other window", async () => {
  await React.act(async () => place("c", "3"));
  await withLocks(() =>
    twoWindows(["a", "b", "c"], async (windows) => {
      await React.act(async () => windows[1]!().changeOrder(["b", "a", "c"], "b"));
      await React.act(async () => windows[0]!().changeOrder(["c", "a", "b"], "c"));
      assert.equal(calls.length, 1);
      await answer(0, "no answer");
      assert.equal(calls.length, 2);
      const both = calls[1]!.ids;
      assert.ok(both.indexOf("c") < both.indexOf("a") && both.indexOf("b") < both.indexOf("a"));
      assert.equal(calls[1]!.moved, undefined);
      await answer(1);
      assert.deepEqual(stored(), both);
      assert.equal(window.localStorage.getItem(UNSENT), null);
      assert.equal(calls.length, 2);
    }),
  );
  await React.act(async () => place("c", null));
});

void test("a window does not put the engine's older list over the move that another window saved", async () => {
  await twoWindows(["a", "b"], async (windows, heard) => {
    await React.act(async () => windows[0]!().changeOrder(["b", "web", "a"], "b"));
    await answer(0);
    // The engine's next list did not come yet.
    await heard();
    assert.deepEqual(windows[1]!().order, ["b", "web", "a"]);
  });
});

void test("a move during the call of another move does not lose its new chat to it", async () => {
  await React.act(async () => place("c", "3"));
  await withLocks(() =>
    twoWindows(["a", "b", "c"], async (windows) => {
      await React.act(async () => windows[0]!().changeOrder(["new", "b", "a", "c"], "b"));
      await React.act(async () => windows[1]!().changeOrder(["a", "b", "c", "new"], "new"));
      await answer(0);
      await answerAll(1);
      assert.deepEqual(stored(), ["b", "a", "c", "new"]);
    }),
  );
  await React.act(async () => place("c", null));
});

void test("with a full storage, another window does not end the mark of a move that only this window has", async () => {
  window.localStorage.setItem(UNSENT, "theirs");
  await mounted(["web", "a", "b"], true, async () => {
    await answer(0, "no answer");
    const write = dom.window.Storage.prototype.setItem;
    dom.window.Storage.prototype.setItem = () => {
      throw new Error("full");
    };
    try {
      await React.act(async () => view.changeOrder(["web", "b", "a"], "b"));
      await answer(1, "no answer");
      // The other window sent the old list and ended its mark.
      window.localStorage.removeItem(UNSENT);
      await React.act(async () => void window.dispatchEvent(new dom.window.StorageEvent("storage", { key: UNSENT })));
      await answer(2, "no answer");
      assert.deepEqual(view.order, ["web", "b", "a"]);
      await React.act(async () => place("b", "20"));
      assert.deepEqual(calls.at(-1)!.ids, ["b", "a"]);
      assert.equal(calls.length, 4);
      await answer(3);
    } finally {
      dom.window.Storage.prototype.setItem = write;
    }
    await React.act(async () => place("b", "2"));
  });
});

void test("with a full storage, a move that got no answer goes to the engine as the user made it", async () => {
  await mounted(["web", "a", "b"], true, async () => {
    const write = dom.window.Storage.prototype.setItem;
    dom.window.Storage.prototype.setItem = () => {
      throw new Error("full");
    };
    try {
      await React.act(async () => view.changeOrder(["web", "b", "a"], "b"));
      await answer(0, "no answer");
      assert.deepEqual(view.order, ["web", "b", "a"]);
      assert.deepEqual([calls[1]!.ids, calls[1]!.moved], [["b", "a"], undefined]);
      await answer(1);
      assert.deepEqual(view.order, ["web", "b", "a"]);
      assert.equal(calls.length, 2);
    } finally {
      dom.window.Storage.prototype.setItem = write;
    }
  });
});

// The engine puts "a" next to "b" in the list that it gets, so a wrong name takes "b" along.
void test("a move by one row does not undo the move of its neighbour in another window", async () => {
  await React.act(async () => {
    place("c", "3");
    place("d", "4");
  });
  await withLocks(() =>
    twoWindows(["a", "b", "c", "d"], async (windows) => {
      await React.act(async () => windows[1]!().changeOrder(["a", "c", "d", "b"], "b"));
      await React.act(async () => windows[0]!().changeOrder(["b", "a", "c", "d"], "a"));
      await answerAll(0);
      assert.deepEqual(calls.map(({ ids, moved }) => [ids, moved]), [
        [["a", "c", "d", "b"], ["b"]],
        [["c", "d", "b", "a"], ["a"]],
      ]);
      assert.deepEqual(stored(), ["c", "d", "b", "a"]);
    }),
  );
  await React.act(async () => {
    place("c", null);
    place("d", null);
  });
});

void test("a web chat stays in its place when the engine's list comes before the answer to a move", async () => {
  await mounted(["a", "web", "b"], true, async () => {
    await React.act(async () => view.changeOrder(["b", "a", "web"], "b"));
    await React.act(async () => place("b", "0"));
    assert.deepEqual(view.order, ["b", "a", "web"]);
    await answer(0);
    assert.deepEqual(view.order, ["b", "a", "web"]);
    assert.deepEqual(stored(), ["b", "a", "web"]);
    await React.act(async () => place("b", "2"));
  });
});

for (const early of [true, false])
  void test(`a web chat stays under its chat when the engine's order is not the stored one; the list comes ${early ? "before" : "after"} the answer`, async () => {
    // Another device put "c" before "b".
    await React.act(async () => place("c", "15"));
    await mounted(["a", "b", "web", "c"], true, async () => {
      assert.deepEqual(view.order, ["a", "c", "b", "web"]);
      await React.act(async () => view.changeOrder(["c", "b", "web", "a"], "a"));
      const list = () => React.act(async () => place("a", "3"));
      if (early) await list();
      assert.deepEqual(view.order, ["c", "b", "web", "a"]);
      await answer(0);
      if (!early) await list();
      assert.deepEqual(view.order, ["c", "b", "web", "a"]);
      assert.deepEqual(stored(), ["c", "b", "web", "a"]);
      await React.act(async () => place("a", "1"));
      // The user drags the chat above "web" away: "web" stays.
      assert.deepEqual(view.order, ["a", "c", "b", "web"]);
      await React.act(async () => view.changeOrder(["b", "a", "c", "web"], "b"));
      if (early) await React.act(async () => place("b", "0"));
      assert.deepEqual(view.order, ["b", "a", "c", "web"]);
      await answer(1);
      await React.act(async () => place("b", "00"));
      assert.deepEqual(view.order, ["b", "a", "c", "web"]);
      await React.act(async () => place("b", "2"));
    });
    await React.act(async () => place("c", null));
  });

const WEB_ROW = [{ id: "web", pinned: false }];

/** Each step changes only chat `id`; the other chats must stay as `others`, also after a restart. */
async function othersStay(id: string, others: string[], steps: Array<[string | null, boolean]>, stop: [string, boolean]) {
  const check = (when: string) => assert.deepEqual(view.order.filter((chat) => chat !== id), others, when);
  await mounted(stored(), true, async () => {
    check("before");
    for (const [key, pinned] of steps) {
      await React.act(async () => place(id, key, { pinned }));
      check(`${key} ${pinned}`);
    }
  }, WEB_ROW);
  await mounted(stored(), true, async () => check("restart"), WEB_ROW);
  await React.act(async () => place(id, ...([stop[0], { pinned: stop[1] }] as const)));
}

void test("a pin, an unpin, done, active again and a move of one chat do not move a web chat", async () => {
  await React.act(async () => place("c", "3"));
  window.localStorage.removeItem(PLACES);
  window.localStorage.setItem(ORDER, JSON.stringify(["a", "b", "web", "c"]));
  await othersStay(
    "b",
    ["a", "web", "c"],
    [["5", true], ["2", false], [null, false], ["0", false], ["9", false], ["2", false], ["5", true]],
    ["2", false],
  );
  await React.act(async () => place("c", null));
});

void test("an unpinned chat that goes last does not move the web chat at the top", async () => {
  await React.act(async () => {
    place("c", "1", { pinned: true });
    place("d", "2", { pinned: true });
  });
  window.localStorage.removeItem(PLACES);
  window.localStorage.setItem(ORDER, JSON.stringify(["c", "d", "web", "a", "b"]));
  await othersStay("d", ["c", "web", "a", "b"], [["9", false], ["0", true], ["9", false]], ["2", true]);
  await React.act(async () => {
    place("c", null, { pinned: false });
    place("d", null, { pinned: false });
  });
});

void test("a chat above a web chat that was pinned before this browser kept places does not hold it", async () => {
  await React.act(async () => place("c", "1", { pinned: true }));
  window.localStorage.removeItem(PLACES);
  await mounted(["a", "c", "web", "b"], true, async () => {
    assert.deepEqual(view.order, ["c", "a", "web", "b"]);
  }, WEB_ROW);
  await React.act(async () => place("c", null, { pinned: false }));
});

void test("a web chat does not move when the engine's new keys come before the answer to the whole order", async () => {
  await React.act(async () => place("c", "3"));
  await mounted(["a", "web", "b", "c"], false, async () => {
    await React.act(async () => view.changeOrder(["a", "web", "c", "b"], "c"));
    await answer(0, "no answer");
    for (let index = 1; index < calls.length; index += 1) {
      await React.act(async () => {
        place("a", "4");
        place("c", "5");
        place("b", "6");
      });
      assert.deepEqual(view.order, ["a", "web", "c", "b"]);
      await answer(index, { keys: { a: "4", c: "5", b: "6" }, rewritten: true });
    }
    // The next list also has a pin of the chat above the web chat.
    await React.act(async () => place("a", "1", { pinned: true }));
    assert.deepEqual(view.order, ["a", "web", "c", "b"]);
    await React.act(async () => place("a", "9", { pinned: false }));
    assert.deepEqual(view.order, ["web", "c", "b", "a"]);
  }, WEB_ROW);
  await React.act(async () => {
    place("a", "1");
    place("b", "2");
    place("c", null);
  });
});

void test("two windows with moves that the storage did not take do not write their places without end", async () => {
  const write = dom.window.Storage.prototype.setItem;
  let full = true;
  let writes = 0;
  await twoWindows(
    ["a", "b", "web"],
    async (windows) => {
      dom.window.Storage.prototype.setItem = function (key: string, value: string) {
        // Without a stop here, a fault in the hook uses all memory.
        if (full || (key === PLACES && ++writes > 50)) throw new Error("full");
        write.call(this, key, value);
      };
      try {
        await React.act(async () => windows[0]!().changeOrder(["a", "web", "b"], "web"));
        // The whole order goes after this, so both windows make their places again.
        await answer(0, "no answer");
        await answer(1);
        await React.act(async () => windows[1]!().changeOrder(["web", "a", "b"], "web"));
        await answer(2, "no answer");
        await answer(3);
        full = false;
        // The next list has the keys of the last answer.
        await React.act(async () => {
          place("a", "k0");
          place("b", "k1");
        });
        assert.ok(writes < 5, `${writes} writes`);
        assert.deepEqual(windows.map((read) => read().order), [["a", "web", "b"], ["web", "a", "b"]]);
      } finally {
        dom.window.Storage.prototype.setItem = write;
      }
      await React.act(async () => {
        place("a", "1");
        place("b", "2");
      });
    },
    WEB_ROW,
  );
});

/** The engine's chats "a", "b" and "c" with these keys during `body`. "b" and "d" can have the same key. */
async function withKeys(keys: Record<string, string>, body: () => Promise<void>): Promise<void> {
  await React.act(async () => Object.entries(keys).forEach(([id, key]) => place(id, key)));
  try {
    await body();
  } finally {
    await React.act(async () => {
      for (const id of Object.keys(keys)) place(id, null, { pinned: false });
      place("a", "1");
      place("b", "2");
    });
  }
}

void test("a web chat between two chats with the same key stays there, also after new lists and a restart", async () => {
  await withKeys({ a: "1", b: "n", d: "n" }, async () => {
    await mounted(["a", "b", "d", "web"], true, async () => {
      await React.act(async () => view.changeOrder(["a", "b", "web", "d"], "web"));
      await answer(0);
      assert.deepEqual(view.order, ["a", "b", "web", "d"]);
      // A new message puts "d" before "b" in the list of the engine.
      await React.act(async () => place("b", "n", { updatedAt: "2027-01-01T00:00:00.000Z" }));
      await React.act(async () => place("d", "n", { updatedAt: "2027-01-02T00:00:00.000Z" }));
      assert.deepEqual(view.order, ["a", "b", "web", "d"]);
    }, WEB_ROW);
    await mounted(stored(), true, async () => assert.deepEqual(view.order, ["a", "b", "web", "d"]), WEB_ROW);
  });
});

for (const early of [true, false])
  void test(`a drop between two equal keys gives all chats new keys; the web chat stays, the list comes ${early ? "before" : "after"} the answer`, async () => {
    await withKeys({ a: "1", b: "n", c: "z", d: "n" }, async () => {
      const wanted = ["a", "web", "b", "c", "d"];
      const list = () =>
        React.act(async () => {
          place("a", "k0");
          place("b", "k1");
          place("c", "k2");
          place("d", "k3");
        });
      await mounted(["a", "web", "b", "d", "c"], true, async () => {
        await React.act(async () => view.changeOrder(wanted, "c"));
        assert.deepEqual(calls[0]!.moved, ["c"]);
        if (early) await list();
        assert.deepEqual(view.order, wanted);
        // The engine says in its answer that it gave all chats new keys.
        await answer(0, { keys: { a: "k0", b: "k1", c: "k2", d: "k3" }, rewritten: true });
        assert.deepEqual(view.order, wanted);
        if (!early) await list();
        assert.deepEqual(view.order, wanted);
      }, WEB_ROW);
      await mounted(stored(), true, async () => assert.deepEqual(view.order, wanted), WEB_ROW);
    });
  });

void test("a web chat that the user drags and then pins before the next list goes to the top and stays there", async () => {
  await React.act(async () => place("p", "5", { pinned: true }));
  let setPinned: (pinned: boolean) => void = () => {};
  const Window = () => {
    const [pinned, set] = React.useState(false);
    setPinned = set;
    view = useChatOrder(React.useMemo(() => [{ id: "web", pinned }], [pinned]));
    return null;
  };
  window.localStorage.removeItem(PLACES);
  window.localStorage.setItem(ORDER, JSON.stringify(["p", "a", "b", "web"]));
  window.localStorage.setItem(COPIED, "1");
  calls.length = 0;
  const root = createRoot(document.createElement("div"));
  await React.act(async () => root.render(<Window />));
  await React.act(async () => view.changeOrder(["p", "a", "web", "b"], "web"));
  await answer(0);
  await React.act(async () => setPinned(true));
  assert.deepEqual(view.order, ["web", "p", "a", "b"]);
  await React.act(async () => place("b", "20"));
  assert.deepEqual(view.order, ["web", "p", "a", "b"]);
  await React.act(async () => setPinned(false));
  assert.deepEqual(view.order, ["p", "a", "web", "b"]);
  await React.act(async () => root.unmount());
  await React.act(async () => {
    place("p", null, { pinned: false });
    place("b", "2");
  });
});

for (const broken of ["{", "null", "[1]", '{"web":null,"x":{"key":1}}'])
  void test(`broken places ${broken} do not hide a move that the engine did not get`, async () => {
    window.localStorage.setItem(ORDER, JSON.stringify(["b", "web", "a"]));
    window.localStorage.setItem(UNSENT, "1");
    window.localStorage.setItem(PLACES, broken);
    await mounted(["b", "web", "a"], true, async () => {
      assert.deepEqual(view.order, ["b", "web", "a"]);
      assert.deepEqual(calls.map(({ method, ids }) => [method, ids]), [["setOrder", ["b", "a"]]]);
      await answer(0);
      assert.deepEqual(view.order, ["b", "web", "a"]);
      assert.equal(window.localStorage.getItem(UNSENT), null);
    }, WEB_ROW);
  });

void test("the places of a web chat go when the chat is deleted, not when it is missing from a list", async () => {
  window.localStorage.removeItem(PLACES);
  const places = () => Object.keys(JSON.parse(window.localStorage.getItem(PLACES) ?? "{}") as object);
  await mounted(["a", "gone", "b"], true, async () => {}, [{ id: "gone", pinned: false }]);
  assert.deepEqual(places(), ["gone"]);
  await mounted(stored(), true, async () => {
    await React.act(async () => place("b", "20"));
    assert.deepEqual(places(), ["gone"]);
    serverDeletes = false;
    await React.act(async () => void (await deleteConversation("gone")));
    assert.deepEqual(places(), ["gone"]);
    serverDeletes = true;
    await React.act(async () => void (await deleteConversation("gone")));
    assert.deepEqual(places(), []);
    await React.act(async () => place("b", "2"));
  });
});

/** The user moves "b" to the top in `start`. T3 gives all chats new keys for it, because of `keys`. */
for (const [name, pinned, keys] of [
  ["equal keys", false, { a: "1", b: "n", c: "n" }],
  ["a pinned chat with no own key", true, { a: "~1", b: "~2", c: "~3" }],
] as const)
  void test(`without locks, no window sends a list that lacks the open move of another window: ${name}`, async () => {
    await withKeys(keys, async () => {
      await React.act(async () => Object.entries(keys).forEach(([id, key]) => place(id, key, { pinned })));
      await twoWindows(["a", "b", "c"], async (windows, heard) => {
        await React.act(async () => windows[0]!().changeOrder(["b", "a", "c"], "b"));
        await heard();
        await React.act(async () => windows[1]!().changeOrder(["b", "a", "web", "c"], "web"));
        for (let index = 0; index < calls.length; index += 1) {
          await answer(index);
          await heard();
        }
        assert.ok(calls.length > 1);
        assert.deepEqual(calls.map(({ ids }) => ids).filter((ids) => ids.join() !== "b,a,c"), []);
        assert.deepEqual(stored(), ["b", "a", "web", "c"]);
        assert.deepEqual(windows.map((read) => read().order), [stored(), stored()]);
      }, [{ id: "web", pinned }]);
    });
  });

void test("a window that closes after the engine took its move, and before the answer, does not lose the move", async () => {
  await withKeys({ a: "1", b: "n", c: "n" }, async () => {
    window.localStorage.removeItem(PLACES);
    await withLocks(() =>
      mounted(["a", "web", "b", "c"], true, async () => {
        await React.act(async () => view.changeOrder(["b", "a", "web", "c"], "b"));
        assert.equal(calls.length, 1);
      }, WEB_ROW),
    );
    // The engine took the move and gave all chats new keys.
    await React.act(async () => ["b", "a", "c"].forEach((id, index) => place(id, `k${index}`)));
    await withLocks(() =>
      mounted(stored(), true, async () => {
        assert.deepEqual(view.order, ["b", "a", "web", "c"]);
        await answerAll(0);
        assert.deepEqual(calls.map(({ ids }) => ids), [["b", "a", "c"]]);
        assert.deepEqual(view.order, ["b", "a", "web", "c"]);
        // Later moves of the engine count again.
        await React.act(async () => place("c", "a"));
        assert.deepEqual(view.order, ["c", "b", "a", "web"]);
      }, WEB_ROW),
    );
  });
});

void test("a move of another device during the drag of a web chat shows in both windows, when the engine gave no new keys", async () => {
  await withKeys({ a: "1", b: "n", c: "n" }, () =>
    withLocks(() =>
      twoWindows(["a", "web", "b", "c"], async (windows, heard) => {
        await React.act(async () => windows[0]!().changeOrder(["a", "b", "web", "c"], "web"));
        await heard();
        await React.act(async () => place("c", "0"));
        await answer(0);
        await heard();
        assert.deepEqual(stored(), ["c", "a", "b", "web"]);
        assert.deepEqual(windows.map((read) => read().order), [stored(), stored()]);
      }, WEB_ROW),
    ),
  );
});

void test("a pin and an unpin of a web chat show in both windows, also while one waits for the engine's next list", async () => {
  const rows = (pinned: string[]) => ["old", "web"].map((id) => ({ id, pinned: pinned.includes(id) }));
  await withKeys({ p: "50", q: "51", a: "1", b: "n", c: "n" }, async () => {
    await React.act(async () => ["50", "51"].forEach((key, index) => place("pq"[index]!, key, { pinned: true })));
    await withLocks(() =>
      twoWindows(["p", "old", "q", "a", "web", "b", "c"], async (windows, heard, setRows) => {
        const show = (pinned: string[], others: string[], when: string) => {
          const parts = ({ order }: ReturnType<typeof useChatOrder>) =>
            [pinned, others].map((part) => order.filter((id) => part.includes(id)));
          assert.deepEqual(windows.map((read) => parts(read())), [[pinned, others], [pinned, others]], when);
        };
        await React.act(async () => windows[0]!().changeOrder(["a", "b", "web", "c"], "web"));
        await heard();
        // Another device moved "c". The answer tells it before the engine's next list does.
        await answer(0, { keys: { p: "50", q: "51", c: "0", a: "1", b: "n" }, rewritten: false });
        await heard();
        show(["p", "old", "q"], ["c", "a", "b", "web"], "the drag");
        await setRows(rows(["old", "web"]));
        show(["web", "p", "old", "q"], ["c", "a", "b"], "the pin");
        await setRows(rows(["old"]));
        show(["p", "old", "q"], ["c", "a", "b", "web"], "the unpin");
        await setRows(rows([]));
        show(["p", "q"], ["old", "c", "a", "b", "web"], "the unpin of a chat with no place there");
      }, rows(["old"])),
    );
  });
});

void test("a web chat that the user pins goes below the pinned web chat on top in both windows", async () => {
  const rows = (pinned: string[]) => ["first", "web"].map((id) => ({ id, pinned: pinned.includes(id) }));
  await withKeys({ p: "50", a: "1", b: "n", c: "n" }, async () => {
    await React.act(async () => place("p", "50", { pinned: true }));
    await withLocks(() =>
      twoWindows(["first", "p", "a", "web", "b", "c"], async (windows, heard, setRows) => {
        await React.act(async () => windows[0]!().changeOrder(["first", "p", "a", "b", "web", "c"], "web"));
        await heard();
        await answer(0, { keys: { p: "50", c: "0", a: "1", b: "n" }, rewritten: false });
        await heard();
        await setRows(rows(["first", "web"]));
        const pinned = windows.map((read) => read().order.filter((id) => ["first", "web", "p"].includes(id)));
        assert.deepEqual(pinned, [["first", "web", "p"], ["first", "web", "p"]]);
      }, rows(["first"])),
    );
  });
});

/** The web chat "web" in the list of one window. */
const webRow = (pinned: boolean) => [{ id: "web", pinned }];
/** The pinned chats and the others, as one window shows them. */
const partsOf = ({ order }: ReturnType<typeof useChatOrder>, pinned: string[]) =>
  [true, false].map((part) => order.filter((id) => pinned.includes(id) === part).join(" "));

for (const equal of [false, true])
  for (const early of [false, true])
    void test(`a pin that only one window knows stays on top when the other window drags; ${equal ? "equal keys, " : ""}the list comes ${early ? "before" : "after"} the answer`, async () => {
      await withKeys({ p: "5", a: "1", b: "3", c: equal ? "3" : "4" }, async () => {
        await React.act(async () => place("p", "5", { pinned: true }));
        await withLocks(() =>
          twoWindows(["p", "a", "web", "b", "c"], async (windows, heard, setRows) => {
            await setRows(webRow(true), 1);
            await heard();
            const show = (others: string, when: string) =>
              assert.deepEqual(partsOf(windows[1]!(), ["p", "web"]), ["web p", others], when);
            show("a b c", "the pin");
            await React.act(async () => windows[0]!().changeOrder(["p", "a", "web", "c", "b"], "c"));
            await heard();
            show("a c b", "the drag");
            const keys: Record<string, string> = equal ? { p: "k0", a: "k1", c: "k2", b: "k3" } : { p: "5", a: "1", c: "2", b: "3" };
            const list = () =>
              React.act(async () => Object.entries(keys).forEach(([id, key]) => place(id, key, { pinned: id === "p" })));
            if (early) await list();
            await heard();
            show("a c b", "the list or the drag");
            await answer(0, { keys, rewritten: equal });
            await heard();
            show("a c b", "the answer");
            assert.deepEqual(windows[0]!().order, ["p", "a", "web", "c", "b"]);
            await list();
            await setRows(webRow(true), 0);
            await heard();
            show("a c b", "the end");
            assert.deepEqual(partsOf(windows[0]!(), ["p", "web"]), ["web p", "a c b"]);
          }, webRow(false)),
        );
      });
    });

void test("a pin during a drag stays on top when the engine keeps its keys, although two of them are equal", async () => {
  await withKeys({ p: "5", a: "1", b: "3", c: "3" }, async () => {
    await React.act(async () => place("p", "5", { pinned: true }));
    await withLocks(() =>
      twoWindows(["p", "a", "web", "b", "c"], async (windows, heard, setRows) => {
        const show = (when: string) => {
          for (const view of windows) assert.deepEqual(partsOf(view(), ["p", "web"]), ["web p", "c a b"], when);
        };
        await React.act(async () => windows[0]!().changeOrder(["p", "c", "a", "web", "b"], "c"));
        await setRows(webRow(true));
        await heard();
        show("the pin");
        await answer(0, { keys: { p: "5", c: "0", a: "1", b: "3" }, rewritten: false });
        await heard();
        show("the answer");
        await React.act(async () => place("c", "0"));
        await heard();
        show("the list");
      }, webRow(false)),
    );
  });
});

void test("an unpin that only one window knows puts the chat in its old place when the other window drags", async () => {
  await withKeys({ p: "5", a: "1", b: "3", c: "4" }, async () => {
    await React.act(async () => place("p", "5", { pinned: true }));
    await withLocks(() =>
      twoWindows(["p", "a", "b", "web", "c"], async (windows, heard, setRows) => {
        await setRows(webRow(true));
        await setRows(webRow(false), 1);
        await heard();
        const show = (others: string, when: string) =>
          assert.deepEqual(partsOf(windows[1]!(), ["p"]), ["p", others], when);
        show("a b web c", "the unpin");
        await React.act(async () => windows[0]!().changeOrder(["web", "p", "a", "c", "b"], "c"));
        await heard();
        show("a c b web", "the drag");
        await answer(0, { keys: { p: "5", a: "1", c: "2", b: "3" }, rewritten: false });
        await heard();
        show("a c b web", "the answer");
        await React.act(async () => place("c", "2"));
        await setRows(webRow(false), 0);
        await heard();
        show("a c b web", "the end");
        assert.deepEqual(partsOf(windows[0]!(), ["p"]), ["p", "a c b web"]);
      }, webRow(false)),
    );
  });
});

for (const [keyKind, keys] of [
  ["no own keys of the pinned chats", { p: "~5", q: "~6", a: "1", b: "3", c: "4" }],
  ["equal keys", { p: "5", q: "6", a: "1", b: "3", c: "3" }],
  ["normal keys", { p: "5", q: "6", a: "1", b: "3", c: "4" }],
] as const)
  for (const pin of [true, false])
    void test(`${pin ? "a pin" : "an unpin"} and a drag in the new part that only one window knows stay there when the other window drags; ${keyKind}`, async () => {
      const rows = (pinned: boolean) => [{ id: "top", pinned: true }, { id: "w", pinned }];
      const shown = pin ? ["top p w q", "a c b"] : ["top p q", "a w c b"];
      await withKeys(keys, async () => {
        const list = (now: Record<string, string>) =>
          React.act(async () => Object.entries(now).forEach(([id, key]) => place(id, key, { pinned: id === "p" || id === "q" })));
        await list(keys);
        await withLocks(() =>
          twoWindows(pin ? ["top", "p", "q", "a", "w", "b", "c"] : ["top", "p", "w", "q", "a", "b", "c"], async (windows, heard, setRows) => {
            const check = (read: typeof view, when: string) =>
              assert.deepEqual(partsOf(read, pin ? ["top", "p", "q", "w"] : ["top", "p", "q"]), shown, when);
            const show = (window: number, when: string) => check(windows[window]!(), when);
            await setRows(rows(pin), 1);
            await heard();
            await React.act(async () =>
              windows[1]!().changeOrder(pin ? ["top", "p", "w", "q", "a", "b", "c"] : ["top", "p", "q", "a", "w", "b", "c"], "w"));
            await heard();
            for (let index = 0; index < calls.length; index += 1) await answer(index);
            await heard();
            const before = calls.length;
            const order = windows[0]!().order.filter((id) => id !== "c");
            await React.act(async () => windows[0]!().changeOrder(order.toSpliced(order.indexOf("a") + 1, 0, "c"), "c"));
            await heard();
            show(1, "the drag");
            const rewritten = keyKind !== "normal keys";
            const answered: Record<string, string> = rewritten
              ? { p: "k0", q: "k1", a: "k2", c: "k3", b: "k4" }
              : { ...keys, c: "2" };
            assert.equal(calls.length, before + 1);
            await answer(before, { keys: answered, rewritten });
            await heard();
            show(1, "the answer");
            await list(answered);
            await heard();
            show(1, "the list");
            const length = calls.length;
            const restarted = createRoot(document.createElement("div"));
            await React.act(async () => restarted.render(<Harness rows={rows(pin)} />));
            check(view, "a restart");
            await React.act(async () => restarted.unmount());
            assert.equal(calls.length, length);
            await setRows(rows(pin), 0);
            await heard();
            show(0, "the other window knows it too");
            show(1, "the end");
          }, rows(!pin)),
        );
      });
    });

void test("a pin and a drag below an engine chat stay when the other window learns the pin during its own drag", async () => {
  const rows = (pinned: boolean) => [{ id: "top", pinned: true }, { id: "w", pinned }];
  const keys = { p: "5", q: "5", a: "1", b: "1", c: "1" };
  await withKeys(keys, async () => {
    await React.act(async () => ["p", "q"].forEach((id) => place(id, "5", { pinned: true })));
    await withLocks(() =>
      twoWindows(["top", "p", "q", "a", "w", "b", "c"], async (windows, heard, setRows) => {
        const shown = (window: number) => partsOf(windows[window]!(), ["top", "p", "q", "w"]);
        await setRows(rows(true), 1);
        await React.act(async () => windows[1]!().changeOrder(["top", "p", "w", "q", "a", "b", "c"], "w"));
        await heard();
        for (let index = 0; index < calls.length; index += 1) await answer(index);
        await heard();
        const before = calls.length;
        const order = windows[0]!().order.filter((id) => id !== "c");
        await React.act(async () => windows[0]!().changeOrder(order.toSpliced(order.indexOf("a") + 1, 0, "c"), "c"));
        await heard();
        await setRows(rows(true), 0);
        await heard();
        assert.deepEqual([shown(0), shown(1)], [["top p w q", "a c b"], ["top p w q", "a c b"]]);
        await answer(before, { keys: { p: "k0", q: "k1", a: "k2", c: "k3", b: "k4" }, rewritten: true });
        await heard();
        assert.deepEqual([shown(0), shown(1)], [["top p w q", "a c b"], ["top p w q", "a c b"]]);
      }, rows(false)),
    );
  });
});

for (const [what, before, after, shown] of [
  ["a pin", ["top"], ["top", "w"], ["top w p q", "a b c"]],
  ["an unpin", ["top", "w"], ["w"], ["w p q", "top a b c"]],
] as const)
  void test(`${what} during an open drag does not move the other chats, before and after the list`, async () => {
    const rows = (pinned: readonly string[]) => ["top", "w"].map((id) => ({ id, pinned: pinned.includes(id) }));
    await withKeys({ p: "5", q: "6", a: "1", b: "3", c: "3" }, async () => {
      await React.act(async () => {
        place("p", "5", { pinned: true });
        place("q", "6", { pinned: true });
      });
      const ids = before.length === 1 ? ["top", "p", "q", "a", "w", "b", "c"] : ["top", "w", "p", "q", "a", "b", "c"];
      await withLocks(() =>
        twoWindows(ids, async (windows, heard, setRows) => {
          const check = (when: string) => assert.deepEqual(partsOf(windows[0]!(), [...after, "p", "q"]), shown, when);
          const order = windows[0]!().order.filter((id) => id !== "a");
          await React.act(async () => windows[0]!().changeOrder(order.toSpliced(order.indexOf("b"), 0, "a"), "a"));
          await setRows(rows(after), 0);
          check("the pin");
          const keys = { p: "k0", q: "k1", a: "k2", b: "k3", c: "k4" };
          await answer(0, { keys, rewritten: true });
          await heard();
          check("the answer");
          await React.act(async () =>
            Object.entries(keys).forEach(([id, key]) => place(id, key, { pinned: id === "p" || id === "q" })));
          await heard();
          check("the list");
        }, rows(before)),
      );
    });
  });

void test("a storage that refuses the order but takes the pinned chats keeps those of its order", async () => {
  const rows = ["top", "w"].map((id) => ({ id, pinned: true }));
  await withKeys({ p: "5", q: "6", a: "1", b: "3" }, async () => {
    await React.act(async () => {
      place("p", "5", { pinned: true });
      place("q", "6", { pinned: true });
    });
    await withLocks(() =>
      twoWindows(["top", "p", "q", "a", "w", "b"], async (windows, heard, setRows) => {
        await React.act(async () => windows[0]!().changeOrder(["top", "p", "q", "b", "a", "w"], "b"));
        await answer(0, { keys: { p: "5", q: "6", a: "1", b: "0" }, rewritten: false });
        await heard();
        await setRows(rows);
        const shown = partsOf(windows[1]!(), ["top", "w", "p", "q"])[0];
        const write = dom.window.Storage.prototype.setItem;
        dom.window.Storage.prototype.setItem = function (key: string, value: string) {
          if (key === ORDER) throw new Error("full");
          write.call(this, key, value);
        };
        try {
          const order = windows[0]!().order.filter((id) => id !== "a");
          await React.act(async () => windows[0]!().changeOrder(order.toSpliced(order.indexOf("b"), 0, "a"), "a"));
          await heard();
          assert.equal(partsOf(windows[1]!(), ["top", "w", "p", "q"])[0], shown);
        } finally {
          dom.window.Storage.prototype.setItem = write;
        }
        for (let index = 1; index < calls.length; index += 1) await answer(index);
        await heard();
        assert.equal(partsOf(windows[1]!(), ["top", "w", "p", "q"])[0], shown);
      }, [{ id: "top", pinned: true }, { id: "w", pinned: false }]),
    );
  });
});

void test("a web chat with no place yet that got its pin with the engine off stays on top when the engine is on", async () => {
  await withKeys({ p: "5", a: "1" }, async () => {
    await React.act(async () => place("p", "5", { pinned: true }));
    window.localStorage.setItem(ORDER, JSON.stringify(["p", "a", "web"]));
    window.localStorage.setItem(PLACES, "{}");
    window.localStorage.setItem(PINNED, JSON.stringify(["p"]));
    for (const when of ["the first list", "a restart"])
      await mounted(["p", "a", "web"], true, async () => assert.equal(partsOf(view, ["p", "web"])[0], "web p", when), webRow(true));
  });
});

void test("the pinned chats of a kept order that are missing or broken move no chat", async () => {
  for (const broken of [null, "{", '{"web":1}'])
    await withKeys({ p: "5", a: "1", b: "3", c: "4" }, async () => {
      await React.act(async () => place("p", "5", { pinned: true }));
      await withLocks(() =>
        twoWindows(["p", "web", "a", "b", "c"], async (windows, heard) => {
          await React.act(async () => windows[0]!().changeOrder(["p", "web", "a", "c", "b"], "c"));
          if (broken === null) window.localStorage.removeItem(PINNED);
          else window.localStorage.setItem(PINNED, broken);
          await heard();
          assert.deepEqual(windows[1]!().order, ["p", "web", "a", "c", "b"]);
          await answer(0);
        }, WEB_ROW.map((row) => ({ ...row, pinned: true }))),
      );
    });
});

void test("an engine chat that one window drags above a top web chat shows there in the other window too, also after its own drag", async () => {
  await withKeys({ a: "1", b: "m", c: "n" }, () =>
    withLocks(() =>
      twoWindows(["web", "a", "b", "c"], async (windows, heard) => {
        const show = (order: string[], when: string) =>
          assert.deepEqual(windows.map((read) => read().order), [order, order], when);
        await React.act(async () => windows[0]!().changeOrder(["b", "web", "a", "c"], "b"));
        await heard();
        show(["b", "web", "a", "c"], "before the answer");
        await React.act(async () => windows[1]!().changeOrder(["b", "c", "web", "a"], "c"));
        await answer(0);
        await heard();
        await answer(1, { keys: { b: "k0", c: "k1", a: "k2" }, rewritten: true });
        await heard();
        show(["b", "c", "web", "a"], "after both answers");
      }, WEB_ROW),
    ),
  );
});

void test("the storage has no copy of the engine's keys", async () => {
  await withKeys({ a: "1", b: "n", c: "n" }, async () => {
    await mounted(["a", "b", "c"], true, async () => {
      await React.act(async () => view.changeOrder(["b", "a", "c"], "b"));
      await answerAll(0);
      const names = Object.keys(window.localStorage).filter((name) => name.startsWith(ORDER));
      assert.deepEqual(names.filter((name) => ![ORDER, COPIED, UNSENT, PLACES, PINNED].includes(name)), []);
    });
  });
});

void test("a refused move of a web chat gives its old place back", async () => {
  await withKeys({ a: "1", b: "2" }, async () => {
    await mounted(["web", "a", "b"], true, async () => {
      await React.act(async () => view.changeOrder(["a", "b", "web"], "web"));
      await answer(0, false);
      assert.deepEqual(view.order, ["web", "a", "b"]);
      await React.act(async () => view.changeOrder(["web", "b", "a"], "b"));
      await answer(1);
      assert.deepEqual(view.order, ["web", "b", "a"]);
    }, WEB_ROW);
  });
});

void test("a refused move keeps the place that the web chat had after the engine moved its neighbour", async () => {
  await withKeys({ a: "1", b: "2" }, async () => {
    await mounted(["a", "web", "b"], true, async () => {
      await React.act(async () => place("a", "3"));
      assert.deepEqual(view.order, ["web", "b", "a"]);
      const before = JSON.parse(window.localStorage.getItem(PLACES)!) as unknown;
      assert.deepEqual(before, { web: { key: "1", id: "a" } });
      await React.act(async () => view.changeOrder(["b", "a", "web"], "web"));
      await answer(0, false);
      assert.deepEqual(view.order, ["web", "b", "a"]);
      assert.deepEqual(JSON.parse(window.localStorage.getItem(PLACES)!), before);
    }, WEB_ROW);
  });
});

void test("three moves before the first answer of the engine keep the place of a web chat", async () => {
  await withKeys({ a: "1", b: "2" }, async () => {
    await mounted(["web", "a", "b"], true, async () => {
      await React.act(async () => view.changeOrder(["b", "web", "a"], "b"));
      await React.act(async () => view.changeOrder(["b", "a", "web"], "a"));
      await React.act(async () => view.changeOrder(["a", "b", "web"], "b"));
      for (const index of [0, 1, 2]) {
        await answer(index);
        assert.deepEqual(view.order, ["a", "b", "web"]);
      }
      assert.deepEqual(stored(), ["a", "b", "web"]);
    }, WEB_ROW);
  });
});

void test("a list with the keys of a move that got no answer is older than the next answer of the engine", async () => {
  await withKeys({ a: "1", b: "3" }, async () => {
    await mounted(["web", "a", "b"], true, async () => {
      await React.act(async () => view.changeOrder(["b", "web", "a"], "b"));
      await answer(0, "no answer");
      assert.equal(calls.length, 2);
      await React.act(async () => place("b", "0"));
      await answer(1, { keys: { b: "3", a: "4" }, rewritten: true });
      assert.deepEqual(view.order, ["b", "web", "a"]);
      await React.act(async () => {
        place("b", "3");
        place("a", "4");
      });
      assert.deepEqual(view.order, ["b", "web", "a"]);
    }, WEB_ROW);
  });
});

void test("a list with other keys in the same order does not move a web chat when the engine's next list comes", async () => {
  await withKeys({ a: "1", b: "3" }, async () => {
    await mounted(["web", "a", "b"], true, async () => {
      await React.act(async () => view.changeOrder(["b", "web", "a"], "b"));
      await answer(0, "no answer");
      await React.act(async () => {
        place("b", "0");
        place("a", "2");
      });
      await answer(1, { keys: { b: "3", a: "4" }, rewritten: true });
      assert.deepEqual(view.order, ["b", "web", "a"]);
      await React.act(async () => {
        place("b", "3");
        place("a", "4");
      });
      assert.deepEqual(view.order, ["b", "web", "a"]);
    }, WEB_ROW);
  });
});

for (const [name, keys, start, moved, id] of [
  ["its neighbour", { a: "1", b: "2" }, ["a", "web", "b"], ["web", "b", "a"], "a"],
  ["a chat to the top", { a: "1", b: "2" }, ["web", "a", "b"], ["b", "web", "a"], "b"],
  ["a chat between equal keys", { a: "1", b: "2", c: "2" }, ["a", "web", "b", "c"], ["web", "b", "a", "c"], "a"],
] as const)
  void test(`a web chat goes back when a move gets no answer and the engine then refuses it: ${name}`, async () => {
    await withKeys(keys, async () => {
      await mounted([...start], true, async () => {
        await React.act(async () => view.changeOrder([...moved], id));
        await answer(0, "no answer");
        assert.deepEqual(view.order, [...moved]);
        await answer(1, false);
        assert.deepEqual(view.order, [...start]);
      }, WEB_ROW);
    });
  });

void test("the engine accepts a move only at the second time: the web chat under the chat that moved goes back to its neighbour", async () => {
  await withKeys({ a: "1", b: "3" }, async () => {
    await mounted(["a", "b", "web"], true, async () => {
      await React.act(async () => view.changeOrder(["b", "web", "a"], "a"));
      await answer(0, "no answer");
      await React.act(async () => place("b", "3", { title: "new" }));
      // The engine gives a new key to the other chat, as T3 does for a whole list.
      await answer(1, { keys: { b: "0", a: "1" }, rewritten: false });
      assert.deepEqual(view.order, ["b", "web", "a"]);
      await React.act(async () => place("b", "0"));
      assert.deepEqual(view.order, ["b", "web", "a"]);
    }, WEB_ROW);
    await mounted(stored(), true, async () => assert.deepEqual(view.order, ["b", "web", "a"]), WEB_ROW);
  });
});

void test("late lists with the older keys of a chat that moved twice do not change the order; a newer key does", async () => {
  await withKeys({ a: "1", b: "3", c: "5" }, async () => {
    await mounted(["a", "b", "c", "web"], true, async () => {
      const shows = (...ids: string[]) => assert.deepEqual(view.order, ids);
      await React.act(async () => view.changeOrder(["c", "a", "b", "web"], "c"));
      await React.act(async () => view.changeOrder(["a", "c", "b", "web"], "c"));
      await answer(0, { keys: { c: "0", a: "1", b: "3" }, rewritten: false });
      await answer(1, { keys: { a: "1", c: "2", b: "3" }, rewritten: false });
      shows("a", "c", "b", "web");
      await React.act(async () => place("c", "0"));
      shows("a", "c", "b", "web");
      await React.act(async () => place("c", "2"));
      shows("a", "c", "b", "web");
      await React.act(async () => place("c", "0"));
      shows("c", "a", "b", "web");
    }, WEB_ROW);
  });
});

void test("the key of the first of two moves comes during the second call, and is older than its answer", async () => {
  await withKeys({ a: "1", b: "3", c: "5" }, async () => {
    await mounted(["a", "b", "c", "web"], true, async () => {
      await React.act(async () => view.changeOrder(["c", "a", "b", "web"], "c"));
      await React.act(async () => view.changeOrder(["a", "b", "c", "web"], "c"));
      await answer(0, { keys: { c: "0", a: "1", b: "3" }, rewritten: false });
      await React.act(async () => place("c", "0"));
      await answer(1, { keys: { a: "1", b: "3", c: "5" }, rewritten: false });
      assert.deepEqual(view.order, ["a", "b", "c", "web"]);
      await React.act(async () => place("c", "5"));
      assert.deepEqual(view.order, ["a", "b", "c", "web"]);
    }, WEB_ROW);
  });
});

void test("a key that the list shows during a call is older than the answer, until the list shows the answer's key", async () => {
  for (const later of [false, true])
    await withKeys({ a: "1", b: "3", c: "5" }, async () => {
      await mounted(["a", "b", "web", "c"], true, async () => {
        await React.act(async () => view.changeOrder(["b", "a", "web", "c"], "a"));
        await React.act(async () => view.changeOrder(["a", "web", "b", "c"], "b"));
        await answer(0, "no answer");
        if (later) await React.act(async () => place("a", "2"));
        // The key of the lost call, or of another device after the answer's key.
        await React.act(async () => place("a", "4"));
        await answer(1, { keys: { a: "2", b: "3", c: "5" }, rewritten: false });
        const order = later ? ["b", "a", "web", "c"] : ["a", "web", "b", "c"];
        assert.deepEqual(view.order, order);
        if (!later) await React.act(async () => place("a", "2"));
        assert.deepEqual(view.order, order);
      }, WEB_ROW);
    });
});

void test("a web chat whose unpinned move the engine refused goes back between the pinned chats with a new pin", async () => {
  await withKeys({ a: "1", b: "3", c: "5" }, async () => {
    await React.act(async () => {
      place("a", "1", { pinned: true });
      place("b", "3", { pinned: true });
    });
    const shows = (pinned: string) => assert.equal(partsOf(view, ["a", "b", "web"])[0], pinned);
    await mounted(["web", "a", "b", "c"], true, async () => {
      await React.act(async () => view.changeOrder(["a", "web", "b", "c"], "web"));
      await answer(0, { keys: { a: "1", b: "3", c: "5" }, rewritten: false });
      shows("a web b");
    }, webRow(true));
    await mounted(stored(), true, async () => {
      await React.act(async () => view.changeOrder(["a", "b", "c", "web"], "web"));
      await answer(0, false);
    }, webRow(false));
    await mounted(stored(), true, async () => shows("a web b"), webRow(true));
  });
});

void test("the engine gives a chat its key of an earlier answer again, after the list showed another one", async () => {
  await withKeys({ a: "1", b: "3" }, async () => {
    await mounted(["a", "b", "web"], true, async () => {
      await React.act(async () => view.changeOrder(["b", "a", "web"], "b"));
      await answer(0, { keys: { a: "5", b: "4" }, rewritten: true });
      await React.act(async () => view.changeOrder(["a", "b", "web"], "b"));
      await React.act(async () => view.changeOrder(["b", "a", "web"], "b"));
      await answer(1, "no answer");
      // The keys of the call that had no answer.
      await React.act(async () => {
        place("a", "4");
        place("b", "5");
      });
      await answer(2, { keys: { a: "5", b: "4" }, rewritten: true });
      assert.deepEqual(view.order, ["b", "a", "web"]);
    }, WEB_ROW);
  });
});
