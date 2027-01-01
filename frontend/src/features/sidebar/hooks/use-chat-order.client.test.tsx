/*
 * The manual chat order with the engine: a fake backend answers the calls.
 * use-chat-order.render.test.ts runs this through jiti.
 */
import assert from "node:assert/strict";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import type { ChatSummary } from "@/features/local-engine/types";

const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "https://example.test/" });
/** Each `organise` call, and the answer that the test gives to it. */
const calls: Array<{ method: string; ids: string[]; answer: (ok: boolean | "no answer") => void }> = [];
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
    if (!method) return Promise.resolve(new Response("{}", { status: 404 }));
    return new Promise((resolve) => {
      calls.push({
        method,
        ids: (JSON.parse(String(init?.body)) as { args: [string[]] }).args[0],
        answer: (ok) =>
          resolve(
            ok === "no answer"
              ? Response.json({ code: "disconnected", message: "x", reason: "off" }, { status: 503 })
              : new Response(JSON.stringify(ok ? { result: null } : { code: "refused", message: "x" }), {
                  status: ok ? 200 : 409,
                }),
          ),
      });
    });
  },
});

const { createRoot } = await import("react-dom/client");
const { noteEngineChat } = await import("@/features/local-engine/chats");
const { useChatOrder } = await import("./use-chat-order");

after(() => dom.window.close());

const ORDER = "app.sidebar.chats.order";
const COPIED = "app.sidebar.chats.order_in_engine";
const UNSENT = "app.sidebar.chats.order_unsent";
const place = (id: string, orderKey: string | null, more: Partial<ChatSummary> = {}) =>
  noteEngineChat({ id, title: id, pinned: false, archived: false, orderKey, ...more } as ChatSummary);

let view: ReturnType<typeof useChatOrder>;
function Harness() {
  view = useChatOrder();
  return null;
}

async function mounted(stored: string[], copied: boolean, body: () => Promise<void>): Promise<void> {
  calls.length = 0;
  window.localStorage.setItem(ORDER, JSON.stringify(stored));
  if (copied) window.localStorage.setItem(COPIED, "1");
  else window.localStorage.removeItem(COPIED);
  const root = createRoot(document.createElement("div"));
  await React.act(async () => root.render(<Harness />));
  try {
    await body();
  } finally {
    await React.act(async () => root.unmount());
  }
}
const answer = (index: number, ok: boolean | "no answer" = true) => React.act(async () => calls[index]!.answer(ok));
const stored = () => JSON.parse(window.localStorage.getItem(ORDER)!) as string[];

// The first test: no list of the engine came yet.
void test("a move with the engine off goes to the engine when it answers, and shows until then", async () => {
  await mounted(["a", "web", "b"], true, async () => {
    await React.act(async () => view.changeOrder(["b", "web", "a"]));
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
    assert.deepEqual(view.order, ["a", "web", "b"]);
    await React.act(async () => place("a", "1"));
  });
});

void test("a move that gets no answer stays here, also after a restart, and goes with the next list", async () => {
  await mounted(["a", "b", "web"], true, async () => {
    await React.act(async () => view.changeOrder(["web", "b", "a"]));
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
    await React.act(async () => view.changeOrder(["a", "web", "b"]));
    await answer(1);
    assert.deepEqual(view.order, ["a", "web", "b"]);
    await answer(2, "no answer");
    assert.equal(window.localStorage.getItem(UNSENT), "1");
    await React.act(async () => place("b", "2"));
    await answer(3, false);
    assert.equal(window.localStorage.getItem(UNSENT), null);
    assert.deepEqual(view.order, ["a", "web", "b"]);
  });
});

void test("a saved move stays when the move after it fails", async () => {
  await mounted(["a", "b", "web"], true, async () => {
    await React.act(async () => view.changeOrder(["web", "b", "a"]));
    await React.act(async () => view.changeOrder(["b", "web", "a"]));
    await answer(0);
    assert.deepEqual(view.order, ["b", "web", "a"]);
    await answer(1, false);
    assert.deepEqual(view.order, ["web", "b", "a"]);
    assert.deepEqual(stored(), ["web", "b", "a"]);
  });
});

void test("the engine's order shows, and a web chat keeps its place in this browser", async () => {
  await mounted(["b", "web", "a"], true, async () => {
    assert.deepEqual(view.order, ["a", "web", "b"]);
    await React.act(async () => place("a", "3"));
    assert.deepEqual(view.order, ["b", "web", "a"]);
    await React.act(async () => place("a", "1"));
  });
});

void test("a move goes to the engine, and stays on screen until the engine's list has it", async () => {
  await mounted(["a", "web", "b"], true, async () => {
    await React.act(async () => view.changeOrder(["b", "web", "a"]));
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
    await React.act(async () => view.changeOrder(["b", "a", "web"]));
    await answer(0, false);
    assert.deepEqual(view.order, ["a", "b", "web"]);
    assert.deepEqual(stored(), ["a", "b", "web"]);
    await React.act(async () => view.changeOrder(["b", "a", "web"]));
    await React.act(async () => view.changeOrder(["web", "b", "a"]));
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
  });
});
