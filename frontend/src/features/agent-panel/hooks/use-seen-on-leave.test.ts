import assert from "node:assert/strict";
import { test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

const { useResyncOnTurnEnd, useSeenOnLeave } = await import("./use-seen-on-leave.ts");
const { createRoot } = await import("react-dom/client");

interface Props {
  id: string | null;
  busy: boolean;
  shown: boolean;
}

test("the chat on view is marked seen when its turn ends, on a switch, and when it hides", async () => {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  const seen: string[] = [];
  const markSeen = (id: string) => seen.push(id);
  function Probe({ id, busy, shown }: Props) {
    useSeenOnLeave(id, busy, shown, markSeen);
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  const show = (props: Props) => React.act(async () => root.render(React.createElement(Probe, props)));
  try {
    // A new chat gets its id while its first turn runs: no mark yet.
    await show({ id: null, busy: true, shown: true });
    await show({ id: "a", busy: true, shown: true });
    assert.deepEqual(seen, []);
    await show({ id: "a", busy: false, shown: true });
    assert.deepEqual(seen, ["a"]);
    await show({ id: "b", busy: false, shown: true });
    assert.deepEqual(seen, ["a", "a"]);
    await show({ id: "b", busy: false, shown: false });
    assert.deepEqual(seen, ["a", "a", "b"]);

    // A turn that ends, or a switch, while no chat shows marks nothing.
    await show({ id: "b", busy: true, shown: true });
    await show({ id: "b", busy: true, shown: false });
    assert.deepEqual(seen, ["a", "a", "b", "b"]);
    await show({ id: "b", busy: false, shown: false });
    await show({ id: "c", busy: false, shown: false });
    assert.deepEqual(seen, ["a", "a", "b", "b"]);
    // Showing a chat again does not mark the one picked while hidden.
    await show({ id: "c", busy: false, shown: true });
    assert.deepEqual(seen, ["a", "a", "b", "b"]);
  } finally {
    await React.act(async () => root.unmount());
  }
});

test("the chat lists are read again when any chat's turn ends, also one not on view", async () => {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  let reads = 0;
  const resync = () => {
    reads += 1;
  };
  function Probe({ busy }: { busy: ReadonlySet<string> }) {
    useResyncOnTurnEnd(busy, resync);
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  const show = (ids: string[]) =>
    React.act(async () => root.render(React.createElement(Probe, { busy: new Set(ids) })));
  try {
    await show([]);
    await show(["a"]);
    await show(["a", "b"]);
    assert.equal(reads, 0);
    // "b" runs in the background while "a" is on view.
    await show(["a"]);
    assert.equal(reads, 1);
    await show([]);
    assert.equal(reads, 2);
    await show([]);
    assert.equal(reads, 2);
  } finally {
    await React.act(async () => root.unmount());
  }
});
