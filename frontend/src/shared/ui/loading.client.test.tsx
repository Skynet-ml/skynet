/*
 * Mounts the shared loading states and the two hooks that keep clicks fast.
 * loading.render.test.ts runs this file through jiti inside `npm run test:unit`.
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
const { LoadingState } = await import("./loading-state");
const { ChartSkeleton, RowsSkeleton } = await import("./rows-skeleton");
const { rememberWait } = await import("../lib/wait-estimate");
const { useAfterPaint } = await import("../lib/use-after-paint");
const { useStableHandlers } = await import("../lib/use-stable-handlers");
const { hintedCount, layoutHint, resetLayoutHintsForTests, useRememberedCount } = await import(
  "../lib/layout-hint"
);

afterEach(() => {
  unmount();
  localStorage.clear();
  resetLayoutHintsForTests();
});

void test("a short or unknown load has one status with a label and draws bones, no ring", () => {
  const view = render(<LoadingState name="open-artifact" srLabel="Opening the artifact" />);
  assert.equal(view.container.querySelector("[role=status]")!.textContent, "Opening the artifact");
  assert.equal(view.container.querySelector("svg"), null);
  assert.ok(view.container.querySelector("[role=status] [aria-hidden]"));
});

void test("a load with a long forecast has a ring at once, still for reduced motion", async () => {
  rememberWait("load:open-artifact", 9000);
  const view = render(<LoadingState name="open-artifact" srLabel="Opening the artifact" />);
  await act(async () => {});
  const ring = view.container.querySelector("svg");
  assert.equal(ring?.getAttribute("aria-hidden"), "true");
  assert.match(ring?.getAttribute("class") ?? "", /motion-reduce:animate-none/);
});

void test("a list skeleton draws the given rows and speaks only its label", () => {
  const view = render(<RowsSkeleton rows={3} label="Loading datasets" rowClassName="row" />);
  assert.equal(view.container.querySelectorAll(".row").length, 3);
  const status = view.container.querySelector("[role=status]")!;
  assert.equal(status.querySelector(".sr-only")?.textContent, "Loading datasets");
  assert.ok(status.querySelector(".row")!.closest('[aria-hidden="true"]'));
});

void test("a chart skeleton keeps the height of its chart", () => {
  const view = render(<ChartSkeleton height={220} />);
  assert.equal((view.container.firstElementChild as HTMLElement).style.height, "220px");
});

void test("the next load draws as many rows as the last list had", () => {
  function List({ count }: { count: number | null }) {
    useRememberedCount("test-list", count);
    return null;
  }
  const view = render(<List count={null} />);
  assert.equal(hintedCount(layoutHint("test-list"), 4, 20), 4);
  view.rerender(<List count={7} />);
  assert.equal(hintedCount(layoutHint("test-list"), 4, 20), 7);
  view.rerender(<List count={0} />);
  assert.equal(hintedCount(layoutHint("test-list"), 4, 20), 0);
});

void test("a slow body follows the click one paint later", async () => {
  function Body({ value }: { value: string }) {
    return (
      <p>
        {value}/{useAfterPaint(value)}
      </p>
    );
  }
  const view = render(<Body value="v1" />);
  view.rerender(<Body value="v2" />);
  assert.equal(view.container.textContent, "v2/v1");
  await act(() => new Promise((done) => setTimeout(done, 200)));
  assert.equal(view.container.textContent, "v2/v2");
});

void test("stable handlers keep their identity and call the newest version", () => {
  const calls: number[] = [];
  const seen = new Set<unknown>();
  let press = () => {};
  function Row({ turn }: { turn: number }) {
    const actions = useStableHandlers({ press: () => void calls.push(turn) });
    React.useEffect(() => {
      seen.add(actions.press);
      press = actions.press;
    });
    return null;
  }
  const view = render(<Row turn={1} />);
  press();
  view.rerender(<Row turn={2} />);
  press();
  assert.equal(seen.size, 1);
  assert.deepEqual(calls, [1, 2]);
});
