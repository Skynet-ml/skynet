/*
 * Opens a column filter in jsdom and closes it in each way.
 * excel-filter.render.test.ts runs this file through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, afterEach, beforeEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { Root } from "react-dom/client";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "http://localhost/",
  pretendToBeVisual: true,
});
const view = dom.window as unknown as Record<string, unknown>;
const resizeCallbacks = new Set<(entries: unknown[]) => void>();
class Observer {
  constructor(private callback: (entries: unknown[]) => void) {}
  observe() {
    resizeCallbacks.add(this.callback);
  }
  unobserve() {}
  disconnect() {
    resizeCallbacks.delete(this.callback);
  }
}
// jsdom has no layout: an element has a box unless it is in a folded column.
dom.window.Element.prototype.getClientRects = function (this: Element) {
  return (this.closest("[hidden]") ? [] : [{}]) as unknown as DOMRectList;
};
view.ResizeObserver = Observer;
view.__APP_MESSAGES__ = buildActiveCatalog("en");
Object.assign(globalThis, {
  React,
  window: view,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  IS_REACT_ACT_ENVIRONMENT: true,
});
for (const name of Object.getOwnPropertyNames(view)) {
  if (name in globalThis) continue;
  Object.defineProperty(globalThis, name, { configurable: true, get: () => view[name] });
}

const { createRoot } = await import("react-dom/client");
const { ColumnHeader, useColumnFilters } = await import("./excel-filter");

const STATUSES = ["done", "failed", "running"];
const applied: string[][] = [];
let container: HTMLElement;
let root: Root;

/** Lists a column's options only while its filter is open, as the dataset table does. */
function Harness({ statuses }: { statuses: string[] }) {
  const { filters, setColumnFilter, openFilter, setOpenFilter } = useColumnFilters({
    status: new Set(["done"]),
  });
  const column = (key: string, values: string[]) => (
    <ColumnHeader
      label={key}
      sortKey={key}
      currentSort=""
      sortDir="asc"
      onSort={() => {}}
      filterCol={key}
      filterOptions={openFilter === key ? values.map((value) => ({ value, label: value })) : []}
      filters={filters}
      onFilter={(col, next) => {
        applied.push([...next]);
        setColumnFilter(col, next);
      }}
      openFilter={openFilter}
      setOpenFilter={setOpenFilter}
    />
  );
  return (
    <table>
      <thead>
        <tr>
          <th>
            <button type="button" role="checkbox" aria-checked={false} aria-label="Select page" />
          </th>
          {column("status", statuses)}
          {column("owner", ["dana", "noa"])}
        </tr>
      </thead>
    </table>
  );
}

const render = (statuses = STATUSES) =>
  React.act(async () => root.render(<Harness statuses={statuses} />));
const trigger = (label: string) =>
  container.querySelector<HTMLElement>(`button[aria-label="Filter ${label} column"]`)!;
// A closing panel stays mounted for its exit motion in a browser; jsdom has none.
const panel = () => document.querySelector<HTMLElement>('[role="dialog"]');
const boxes = () => [...panel()!.querySelectorAll<HTMLInputElement>('input[type="checkbox"]')];
const checked = () => boxes().map((box) => box.checked);
const click = (el: Element) => React.act(async () => (el as HTMLElement).click());
const button = (text: string) =>
  [...panel()!.querySelectorAll("button")].find((b) => b.textContent === text)!;

beforeEach(async () => {
  applied.length = 0;
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  await render();
});
afterEach(async () => {
  await React.act(async () => root.unmount());
  container.remove();
});
after(() => dom.window.close());

void test("a header name takes its own direction, so a long Latin name keeps its start in Hebrew", () => {
  const name = container.querySelector('th span[title="status"]')!;
  assert.equal(name.getAttribute("dir"), "auto");
});

void test("Cancel closes the panel, keeps the applied filter and drops the draft", async () => {
  await click(trigger("status"));
  assert.deepEqual(checked(), [false, true, false, false]);
  await click(boxes()[2]!);
  await click(button("Cancel"));
  assert.equal(panel(), null);
  assert.deepEqual(applied, []);
  await click(trigger("status"));
  assert.deepEqual(checked(), [false, true, false, false]);
});

void test("Escape closes the panel without a change and returns focus to the trigger", async () => {
  await click(trigger("status"));
  assert.equal(document.activeElement?.getAttribute("type"), "text");
  await click(boxes()[2]!);
  await React.act(async () => {
    document.activeElement!.dispatchEvent(
      new dom.window.KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }),
    );
    await new Promise((resolve) => setTimeout(resolve, 20));
  });
  assert.equal(panel(), null);
  assert.deepEqual(applied, []);
  assert.equal(document.activeElement === trigger("status"), true);
});

void test("Apply sends the draft, and all options selected clears the filter", async () => {
  await click(trigger("status"));
  await click(boxes()[2]!);
  await click(button("Apply"));
  assert.equal(panel(), null);
  await click(trigger("status"));
  await click(boxes()[0]!);
  await click(button("Apply"));
  assert.deepEqual(applied, [["done", "failed"], []]);
});

void test("a new option while the panel is open keeps the draft", async () => {
  await click(trigger("status"));
  await click(boxes()[2]!);
  await render([...STATUSES, "paused"]);
  assert.deepEqual(checked(), [false, true, true, false, false]);
  // "Select all" covers an option that arrives later too.
  await click(boxes()[0]!);
  await render([...STATUSES, "paused", "queued"]);
  assert.equal(checked().every(Boolean), true);
});

void test("the trigger closes its open panel, and another trigger moves the panel", async () => {
  await click(trigger("status"));
  await click(trigger("status"));
  assert.equal(panel(), null);
  await click(trigger("status"));
  await click(trigger("owner"));
  assert.equal(panel()!.getAttribute("aria-label"), "Filter owner column");
});

void test("a scroll of the page closes the panel, a scroll of its own list does not", async () => {
  await click(trigger("status"));
  const scroll = (target: EventTarget) =>
    React.act(async () => void target.dispatchEvent(new dom.window.Event("scroll")));
  await scroll(boxes()[1]!.closest("label")!.parentElement!);
  assert.notEqual(panel(), null);
  await scroll(document);
  assert.equal(panel(), null);
});

void test("a column that folds away closes its panel and focus moves to a visible header", async () => {
  await click(trigger("owner"));
  const resized = () => React.act(async () => resizeCallbacks.forEach((callback) => callback([])));
  // A resize that keeps the column, such as an on-screen keyboard, keeps the panel.
  await resized();
  assert.notEqual(panel(), null);
  trigger("owner").closest("th")!.hidden = true;
  await resized();
  await React.act(async () => void (await new Promise((resolve) => setTimeout(resolve, 20))));
  assert.equal(panel(), null);
  assert.equal(document.activeElement?.getAttribute("aria-label"), "Sort by status");
});

/** Keeps a closed panel mounted, as Radix does in a browser while its exit animation runs. */
async function withExitMotion(run: () => Promise<void>) {
  const original = dom.window.getComputedStyle.bind(dom.window);
  view.getComputedStyle = (el: Element) =>
    new Proxy(original(el), {
      get(style, key) {
        if (key === "animationName")
          return el.getAttribute("data-state") === "closed" ? "exit" : "enter";
        const value = Reflect.get(style, key, style);
        return typeof value === "function" ? value.bind(style) : value;
      },
    });
  try {
    await run();
  } finally {
    view.getComputedStyle = original;
  }
}

void test("a closing panel keeps its rows after the table drops the options", () =>
  withExitMotion(async () => {
    await click(trigger("status"));
    await click(button("Cancel"));
    assert.equal(panel()!.getAttribute("data-state"), "closed");
    assert.equal(boxes().length, STATUSES.length + 1);
    // Another column opens with its own rows, not with these.
    await click(trigger("owner"));
    const next = document.querySelector('[role="dialog"][data-state="open"]')!;
    assert.deepEqual(
      [...next.querySelectorAll("label[title]")].map((row) => row.textContent),
      ["dana", "noa"],
    );
  }));

void test("a panel that opens again before its exit motion ends drops the cancelled draft", () =>
  withExitMotion(async () => {
    await click(trigger("status"));
    await click(boxes()[2]!);
    assert.deepEqual(checked(), [false, true, true, false]);
    await click(button("Cancel"));
    assert.equal(panel()!.getAttribute("data-state"), "closed");
    await click(trigger("status"));
    assert.equal(panel()!.getAttribute("data-state"), "open");
    assert.deepEqual(checked(), [false, true, false, false]);
  }));

const settle = () =>
  React.act(async () => void (await new Promise((resolve) => setTimeout(resolve, 20))));

void test("the focus that returns to the trigger does not scroll the page", async () => {
  await click(trigger("status"));
  const calls: unknown[] = [];
  const button = trigger("status");
  const focus = button.focus.bind(button);
  button.focus = (options) => {
    calls.push(options);
    focus(options);
  };
  await React.act(async () => void document.dispatchEvent(new dom.window.Event("scroll")));
  await settle();
  assert.equal(document.activeElement === button, true);
  assert.deepEqual(calls, [{ preventScroll: true }]);
});

void test("a closing panel does not take the focus from a control outside it", async () => {
  const outside = document.createElement("button");
  document.body.append(outside);
  try {
    await click(trigger("owner"));
    outside.focus();
    trigger("owner").closest("th")!.hidden = true;
    await React.act(async () => resizeCallbacks.forEach((callback) => callback([])));
    await settle();
    assert.equal(panel(), null);
    assert.equal(document.activeElement === outside, true);
  } finally {
    outside.remove();
  }
});
