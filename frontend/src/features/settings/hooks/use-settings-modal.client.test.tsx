/*
 * Mounts the settings provider: opening Settings must not draw its callers again.
 * use-settings-modal.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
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
  localStorage: dom.window.localStorage,
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });

const { createRoot } = await import("react-dom/client");
const { act } = React;

let unmount = () => {};

/** Mount one element; a second call on the result draws it with new props. */
function render(element: React.ReactElement) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const rerender = (next: React.ReactElement) => act(() => root.render(next));
  rerender(element);
  unmount = () => {
    act(() => root.unmount());
    container.remove();
  };
  return { container, rerender };
}
const { SettingsModalProvider, useSettingsActions, useSettingsModal } = await import(
  "./use-settings-modal"
);

afterEach(() => unmount());

void test("a component that only opens Settings is not drawn again when it opens", () => {
  let draws = 0;
  let open: () => void = () => {};
  const Caller = React.memo(function Caller() {
    const actions = useSettingsActions();
    React.useEffect(() => {
      draws += 1;
      open = () => actions.setOpen(true);
    });
    return null;
  });
  function State() {
    return <p>{String(useSettingsModal().open)}</p>;
  }
  const view = render(
    <SettingsModalProvider>
      <Caller />
      <State />
    </SettingsModalProvider>,
  );
  const before = draws;
  act(() => open());
  assert.equal(view.container.textContent, "true");
  assert.equal(draws, before);
});
