/*
 * Mounts the removable rows in jsdom with a fake Element.animate.
 * list-motion.render.test.ts runs this file through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body></body></html>", { pretendToBeVisual: true });
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });

type Fake = {
  row: Element;
  frames: Keyframe[];
  delay: number;
  onfinish?: () => void;
  cancelled: boolean;
};
const played: Fake[] = [];
dom.window.Element.prototype.animate = function (
  this: Element,
  frames: Keyframe[],
  options: KeyframeAnimationOptions,
) {
  const fake: Fake = { row: this, frames, delay: options.delay ?? 0, cancelled: false };
  played.push(fake);
  return Object.assign(fake, { cancel: () => (fake.cancelled = true) });
} as never;

const { createRoot } = await import("react-dom/client");
const { RemovableRow, RowList, rowKey, useListEntrance } = await import("./list-motion");
after(() => dom.window.close());

async function mount(view: React.ReactNode) {
  played.length = 0;
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  const show = (next: React.ReactNode) => React.act(async () => root.render(next));
  await show(view);
  return { host, show, unmount: () => React.act(async () => root.unmount()) };
}

function List({ ids, gone }: { ids: string[]; gone?: (id: string | undefined) => boolean }) {
  return (
    <RowList gone={gone}>
      {ids.map((id) => (
        <RemovableRow key={id} rowId={id}>
          <button>{`open ${id}`}</button>
          <button>{`delete ${id}`}</button>
        </RemovableRow>
      ))}
    </RowList>
  );
}
const rows = (host: Element) => [...host.querySelectorAll("li")].map((li) => li.textContent);
const button = (host: Element, text: string) =>
  [...host.querySelectorAll("button")].find((b) => b.textContent === text)!;

void test("a removed row stays until its motion ends, and the focus goes to the next row", async () => {
  const { host, show, unmount } = await mount(<List ids={["a", "b", "c"]} />);
  assert.equal(played.length, 0, "a list that mounts plays nothing");
  button(host, "delete b").focus();
  await show(<List ids={["a", "c"]} />);
  assert.equal(rows(host).length, 3);
  assert.equal(document.activeElement?.textContent, "delete c");
  // A dialog that closes late gives the focus back to its opener in the leaving row.
  button(host, "delete b").focus();
  assert.equal(document.activeElement?.textContent, "delete c");
  await React.act(async () => played[0]!.onfinish?.());
  assert.equal(rows(host).length, 2);
  await unmount();
});

void test("the last row gives the focus to the row before it", async () => {
  const { host, show, unmount } = await mount(<List ids={["a", "b"]} />);
  button(host, "delete b").focus();
  await show(<List ids={["a"]} />);
  assert.equal(document.activeElement?.textContent, "delete a");
  await unmount();
});

void test("a dialog that closes after the row leaves the focus on the next row", async () => {
  const { host, show, unmount } = await mount(<List ids={["a", "b", "c"]} />);
  button(host, "delete b").focus();
  const dialog = document.body.appendChild(document.createElement("div"));
  dialog.setAttribute("role", "dialog");
  dialog.dataset.state = "closed";
  dialog.tabIndex = -1;
  dialog.focus();
  await show(<List ids={["a", "c"]} />);
  await React.act(async () => played[0]!.onfinish?.());
  assert.equal(document.activeElement, dialog);
  dialog.remove();
  await React.act(async () => new Promise((resolve) => setTimeout(resolve, 80)));
  assert.equal(rows(host).length, 2);
  assert.equal(document.activeElement?.textContent, "delete c");
  await unmount();
});

void test("a row that was not deleted leaves at once", async () => {
  const gone = (id: string | undefined) => id === "b";
  const { host, show, unmount } = await mount(<List ids={["a", "b", "c"]} gone={gone} />);
  await show(<List ids={["b", "c"]} gone={gone} />);
  assert.equal(rows(host).length, 2);
  assert.equal(played.length, 0);
  await show(<List ids={["c"]} gone={gone} />);
  assert.equal(rows(host).length, 2, "the deleted row still fades");
  await unmount();
});

void test("a row that comes back, for example after a refused delete, stops its exit", async () => {
  const { host, show, unmount } = await mount(<List ids={["a", "b"]} />);
  await show(<List ids={["a"]} />);
  await show(<List ids={["a", "b"]} />);
  assert.equal(played[0]!.cancelled, true);
  const row = host.querySelectorAll("li")[1]!;
  assert.equal(row.hasAttribute("aria-hidden"), false);
  assert.equal(row.style.overflow, "");
  await unmount();
});

void test("the entrance plays one time, and only after a skeleton", async () => {
  function Loaded({ loading, ids }: { loading: boolean; ids: string[] }) {
    const ref = React.useRef<HTMLElement>(null);
    useListEntrance(ref, loading);
    if (loading) return <p />;
    return (
      <RowList ref={ref}>
        {ids.map((id) => (
          <li key={id}>{id}</li>
        ))}
      </RowList>
    );
  }
  const ids = Array.from({ length: 15 }, (_, i) => `r${i}`);
  const first = await mount(<Loaded loading={false} ids={[]} />);
  await first.show(<Loaded loading ids={[]} />);
  await first.show(<Loaded loading={false} ids={[]} />);
  await first.show(<Loaded loading ids={[]} />);
  await first.show(<Loaded loading={false} ids={ids} />);
  assert.equal(played.length, 15);
  assert.deepEqual([played[0]!.delay, played[1]!.delay, played[14]!.delay], [0, 30, 360]);
  await first.show(<Loaded loading ids={[]} />);
  await first.show(<Loaded loading={false} ids={ids} />);
  assert.equal(played.length, 15, "a second load plays nothing");
  await first.unmount();
  const cached = await mount(<Loaded loading={false} ids={ids} />);
  assert.equal(played.length, 0, "a list with no skeleton plays nothing");
  await cached.unmount();
});

void test("rowKey tells equal values apart and does not move with the index", () => {
  assert.deepEqual([rowKey(["x", "y"], 1), rowKey(["y"], 0)], ["0:y", "0:y"]);
  assert.equal(rowKey(["y", "y"], 1), "1:y");
});
