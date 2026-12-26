/* undo-delete.render.test.ts runs this file through jiti. */
import assert from "node:assert/strict";
import { after, afterEach, beforeEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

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
  HTMLInputElement: dom.window.HTMLInputElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

const { createRoot } = await import("react-dom/client");
const { ToastContainer, toast } = await import("react-toastify");
const { cancelHeldDeletes, deleteWithUndo, isDeleteHeld, settleDelete, useHeldDeletes } =
  await import("./undo-delete");

let sent: string[] = [];
/** What each request does; without one it succeeds at once. */
let answers: Record<string, () => Promise<void>> = {};

function List() {
  const held = useHeldDeletes();
  return (
    <ul>
      {["a", "b", "c"]
        .filter((id) => !held.has(id))
        .map((id) => (
          <li key={id}>
            <button
              id={`delete-${id}`}
              onClick={(event) =>
                deleteWithUndo({
                  id,
                  message: `${id} goes`,
                  failed: `${id} failed`,
                  send: async () => {
                    sent.push(id);
                    await answers[id]?.();
                  },
                  event,
                  focusAfter: () => document.getElementById("add")?.focus(),
                })
              }
            >
              {id}
            </button>
          </li>
        ))}
      <button id="add">{"+"}</button>
    </ul>
  );
}

const settle = () =>
  React.act(async () => {
    for (let i = 0; i < 5; i += 1) await new Promise((resolve) => setTimeout(resolve, 5));
  });
const rows = () => [...document.querySelectorAll("li")].map((li) => li.textContent);
// jsdom runs no exit animation, so a closed message stays in the document.
const toasts = () => [
  ...document.querySelectorAll<HTMLElement>('.Toastify__toast[data-in="true"]'),
];
const toastOf = (text: string) => {
  const found = toasts().find((el) => el.textContent?.includes(text));
  assert.ok(found, `no toast "${text}"`);
  return found;
};
const undo = (text: string) => toastOf(text).querySelector("button")!;
/** A mouse click has a click count; a click from a key has 0. */
async function click(target: Element, detail = 1) {
  await React.act(async () => {
    target.dispatchEvent(
      new dom.window.MouseEvent("click", { bubbles: true, cancelable: true, detail }),
    );
  });
  await settle();
}
const remove = (id: string, detail = 1) => click(document.getElementById(`delete-${id}`)!, detail);
/** The progress bar is the clock: its animation ends the message. */
async function timeEnds(text: string) {
  const bar = toastOf(text).querySelector(".Toastify__progress-bar--animated")!;
  await React.act(async () => {
    bar.dispatchEvent(new dom.window.Event("animationend", { bubbles: true }));
  });
  await settle();
}

let root: ReturnType<typeof createRoot>;
beforeEach(async () => {
  sent = [];
  answers = {};
  const host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  await React.act(async () =>
    root.render(
      <>
        <List />
        <ToastContainer />
      </>,
    ),
  );
});
afterEach(async () => {
  await React.act(async () => {
    cancelHeldDeletes();
    toast.dismiss();
  });
  await React.act(async () => root.unmount());
  document.body.replaceChildren();
});
after(() => dom.window.close());

void test("the row goes at once and the request goes out once, when the time ends", async () => {
  await remove("b");
  assert.deepEqual(rows(), ["a", "c"]);
  assert.deepEqual(sent, []);
  await timeEnds("b goes");
  assert.deepEqual(sent, ["b"]);
  assert.deepEqual(rows(), ["a", "c"]);
});

void test("Undo puts the row back in its place and sends nothing", async () => {
  await remove("b");
  await click(undo("b goes"));
  assert.deepEqual(rows(), ["a", "b", "c"]);
  assert.deepEqual(sent, []);
});

void test("two deletes have two messages, and each Undo takes back its own row", async () => {
  await remove("a");
  await remove("b");
  assert.deepEqual(rows(), ["c"]);
  await click(undo("a goes"));
  assert.deepEqual(rows(), ["a", "c"]);
  await timeEnds("b goes");
  assert.deepEqual(sent, ["b"]);
});

void test("Undo after the time ended changes nothing", async () => {
  let answer = () => {};
  answers.b = () => new Promise((resolve) => (answer = resolve));
  await remove("b");
  const late = undo("b goes");
  await timeEnds("b goes");
  await click(late);
  assert.deepEqual(rows(), ["a", "c"]);
  answer();
  await settle();
  assert.deepEqual(rows(), ["a", "c"]);
  assert.deepEqual(sent, ["b"]);
});

void test("a refused delete puts the row back in its place with an error", async () => {
  answers.b = () => Promise.reject(new Error("refused"));
  await remove("b");
  await timeEnds("b goes");
  assert.deepEqual(rows(), ["a", "b", "c"]);
  assert.ok(toastOf("b failed"));
  // The row can go again.
  answers = {};
  await remove("b");
  await timeEnds("b goes");
  assert.deepEqual(sent, ["b", "b"]);
});

void test("another account takes every delete back, also one with its request open", async () => {
  let refuse = (_: Error) => {};
  answers.a = () => new Promise((_, reject) => (refuse = reject));
  await remove("a");
  await timeEnds("a goes");
  await remove("b");
  await React.act(async () => cancelHeldDeletes());
  await settle();
  assert.deepEqual(rows(), ["a", "b", "c"]);
  assert.deepEqual(sent, ["a"]);
  refuse(new Error("late"));
  await settle();
  assert.equal(
    toasts().some((el) => el.textContent?.includes("a failed")),
    false,
  );
});

void test("a save in the place of the item stops a waiting delete, and waits for one on its way", async () => {
  await remove("a");
  await React.act(async () => settleDelete("a"));
  assert.equal(isDeleteHeld("a"), false);
  assert.deepEqual(sent, []);

  let answer = () => {};
  answers.b = () => new Promise((resolve) => (answer = resolve));
  await remove("b");
  await timeEnds("b goes");
  let saved = false;
  const save = settleDelete("b").then(() => (saved = true));
  await settle();
  assert.equal(saved, false);
  answer();
  await React.act(async () => save);
  assert.equal(saved, true);
});

void test("a delete with a key moves the focus to Undo, and Tab goes back to the list", async () => {
  await remove("b", 0);
  assert.equal(document.activeElement === undo("b goes"), true);
  const press = (init: KeyboardEventInit) => {
    const event = new dom.window.KeyboardEvent("keydown", {
      bubbles: true,
      cancelable: true,
      ...init,
    });
    React.act(() => void undo("b goes").dispatchEvent(event));
    return event.defaultPrevented;
  };
  // The key that pressed Delete can still be down.
  assert.equal(press({ key: "Enter", repeat: true }), true);
  assert.equal(press({ key: "Enter" }), false);
  assert.equal(press({ key: "Tab" }), true);
  assert.equal(document.activeElement?.id, "add");
  await remove("a", 0);
  await click(undo("a goes"), 0);
  assert.deepEqual(rows(), ["a", "c"]);
  assert.equal(document.activeElement?.id, "add");
});

void test("a mouse delete leaves the focus, and a press on the message does not close it", async () => {
  await remove("b");
  assert.equal(document.activeElement === undo("b goes"), false);
  assert.ok(toastOf("b goes").hasAttribute("data-modal-safe-portal"));
  await click(toastOf("b goes"));
  assert.deepEqual(rows(), ["a", "c"]);
  assert.deepEqual(sent, []);
});
