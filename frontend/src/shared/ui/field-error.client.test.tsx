import assert from "node:assert/strict";
import { test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { createRoot } from "react-dom/client";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
let reduced = false;
const shaken: Element[] = [];
dom.window.matchMedia = (query: string) => ({ matches: reduced, media: query }) as MediaQueryList;
dom.window.Element.prototype.animate = function (this: Element) {
  shaken.push(this);
  return {} as Animation;
};
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
});

const { FieldMessage, refuseInvalidFields, useFieldError } = await import("./field-error");
const { useErrorIsNew } = await import("./agent/chat-error-banner");

type State = ReturnType<typeof useFieldError>;

/** One field with its message, and the hook's state for the test. */
async function mount(bar = false) {
  const state: { current: State | null } = { current: null };
  function Field() {
    const error = useFieldError();
    state.current = error;
    const input = <input {...error.field} />;
    return (
      <>
        {bar ? <div data-field-bar="">{input}</div> : input}
        <FieldMessage id={error.messageId} message={error.message} />
      </>
    );
  }
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  await React.act(async () => root.render(<Field />));
  shaken.length = 0;
  return {
    host,
    input: host.querySelector("input")!,
    act: (run: (state: State) => void) => React.act(async () => run(state.current!)),
    unmount: () => React.act(async () => root.unmount()),
  };
}

void test("a refused value marks, focuses and shakes the field, and names its message", async () => {
  const { host, input, act, unmount } = await mount();
  await act((s) => s.refuse("Wrong code"));
  const alert = host.querySelector('[role="alert"]')!;
  assert.equal(alert.textContent, "Wrong code");
  assert.equal(input.getAttribute("aria-invalid"), "true");
  assert.equal(input.getAttribute("aria-describedby"), alert.id);
  assert.equal(document.activeElement, input);
  assert.deepEqual(shaken, [input]);

  await act((s) => s.refuse("Wrong code"));
  assert.equal(shaken.length, 2, "the same error again shakes again");

  await act((s) => s.clear());
  assert.equal(host.querySelector('[role="alert"]'), null);
  assert.equal(input.getAttribute("aria-invalid"), null);
  assert.equal(input.getAttribute("aria-describedby"), null);
  await unmount();
});

void test("a fault that is not the value's shows its message only", async () => {
  const { host, input, act, unmount } = await mount();
  await act((s) => s.report("No connection"));
  assert.equal(host.querySelector('[role="alert"]')!.textContent, "No connection");
  assert.equal(input.getAttribute("aria-invalid"), null);
  assert.deepEqual(shaken, []);
  await unmount();
});

void test("reduced motion keeps the red state and drops the shake", async () => {
  const { input, act, unmount } = await mount();
  reduced = true;
  await act((s) => s.refuse("Wrong code"));
  reduced = false;
  assert.equal(input.getAttribute("aria-invalid"), "true");
  assert.deepEqual(shaken, []);
  await unmount();
});

void test("a field in a bar shakes with its bar", async () => {
  const { host, act, unmount } = await mount(true);
  await act((s) => s.refuse("Unknown user"));
  assert.deepEqual(shaken, [host.querySelector("[data-field-bar]")]);
  await unmount();
});

void test("a refused form shakes each invalid field and focuses the first", async () => {
  const form = document.body.appendChild(document.createElement("div"));
  form.innerHTML = '<input id="ok"><input id="a" aria-invalid="true"><input id="b" aria-invalid="true">';
  shaken.length = 0;
  refuseInvalidFields(form);
  await new Promise((resolve) => requestAnimationFrame(resolve));
  assert.deepEqual(shaken.map((el) => el.id), ["a", "b"]);
  assert.equal(document.activeElement?.id, "a");
  form.remove();
});

void test("an answer is late after the value changes, the dialog closes or the field goes away", async () => {
  const { host, act, unmount } = await mount();
  let first = () => false;
  let second = () => false;
  await act((s) => (first = s.begin()));
  assert.equal(first(), true);
  await act((s) => s.clear());
  assert.equal(first(), false, "the user typed another value");

  await act((s) => (second = s.begin()));
  assert.equal(first(), false, "a newer save does not make the old answer current");
  assert.equal(second(), true);
  host.setAttribute("role", "dialog");
  host.setAttribute("data-state", "closed");
  assert.equal(second(), false, "the dialog plays its exit");
  host.setAttribute("data-state", "open");
  assert.equal(second(), true);
  await unmount();
  assert.equal(second(), false);
});

void test("an error is new only when it comes while its view is open", async () => {
  let isNew = false;
  function Banner({ open, error }: { open: boolean; error: string | null }) {
    isNew = useErrorIsNew(open, error);
    return null;
  }
  const root = createRoot(document.createElement("div"));
  const show = (open: boolean, error: string | null) =>
    React.act(async () => root.render(<Banner open={open} error={error} />));
  await show(true, null);
  await show(true, "error");
  assert.equal(isNew, true);
  await show(false, "error");
  await show(true, "error");
  assert.equal(isNew, false, "the panel opened again with the old error");
  await show(true, null);
  await show(true, "error");
  assert.equal(isNew, true, "the same error came again");
  await React.act(async () => root.unmount());
});
