import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { JSDOM } from "jsdom";
import { act, createElement } from "react";
import { mergeRepeatedToasts } from "./toast-repeat.ts";

const { window } = new JSDOM("<!doctype html><html><body></body></html>", { pretendToBeVisual: true });
Object.assign(globalThis, {
  window,
  document: window.document,
  HTMLElement: window.HTMLElement,
  requestAnimationFrame: window.requestAnimationFrame.bind(window),
  IS_REACT_ACT_ENVIRONMENT: true,
});
const { createRoot } = await import("react-dom/client");
const { toast, ToastContainer } = await import("react-toastify");
mergeRepeatedToasts(toast);

const root = createRoot(window.document.body.appendChild(window.document.createElement("div")));
await act(async () => root.render(createElement(ToastContainer, { collapseDuration: 0 } as object)));

const boxes = () => [...window.document.querySelectorAll<HTMLElement>(".Toastify__toast")];
const texts = () => boxes().map((box) => box.textContent);
const endAnimation = (el: Element) =>
  act(async () => void el.dispatchEvent(new window.Event("animationend", { bubbles: true })));
const wait = (ms: number) => act(async () => new Promise((done) => setTimeout(done, ms)));

afterEach(async () => {
  await act(async () => toast.dismiss());
  for (const box of boxes()) await endAnimation(box);
  await wait(400);
  assert.equal(boxes().length, 0);
});

void test("the same error again refreshes the open toast and starts its timer again", async () => {
  await act(async () => void toast.error("Save failed"));
  const bar = boxes()[0]!.querySelector('[role="progressbar"]');
  await act(async () => void toast.error("Save failed"));
  assert.deepEqual(texts(), ["Save failed"]);
  assert.notEqual(boxes()[0]!.querySelector('[role="progressbar"]'), bar, "the timer restarts");
  const text = boxes()[0]!.querySelector(".toast-repeat");
  assert.ok(text, "the repeat pulses");
  await act(async () => void toast.error("Save failed"));
  assert.notEqual(boxes()[0]!.querySelector(".toast-repeat"), text, "each repeat pulses and is announced");
});

void test("another text or another type keeps its own toast", async () => {
  await act(async () => {
    toast.error("Save failed");
    toast.error("Upload failed");
    toast.info("Save failed");
  });
  assert.equal(boxes().length, 3);
});

void test("an error that comes back while its toast closes shows again", async () => {
  await act(async () => void toast.error("Save failed"));
  const closing = boxes()[0]!;
  await act(async () => toast.dismiss());
  await act(async () => void toast.error("Save failed"));
  assert.equal(boxes().filter((box) => box !== closing && box.dataset.in === "true").length, 1);
});

void test("a call with its own id keeps that id", async () => {
  await act(async () => {
    toast.error("Save failed");
    assert.equal(toast.error("Save failed", { toastId: "mine" }), "mine");
  });
  assert.equal(boxes().length, 2);
});
