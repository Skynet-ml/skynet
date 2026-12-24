import assert from "node:assert/strict";
import { test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

const { useReloadOnServerTurn, useResyncOnTurnEnd, useSeenOnLeave } = await import(
  "./use-seen-on-leave.ts"
);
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

const NO_ROWS: { id: string; updatedAt: string }[] = [];

test("the chat on view is read again when a server turn that this tab did not run ends", async () => {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  const reloads: string[] = [];
  const reload = (id: string) => reloads.push(id);
  function Probe({ id, busy, server }: { id: string | null; busy: boolean; server: string[] }) {
    useReloadOnServerTurn(id, busy, new Set(server), NO_ROWS, null, reload);
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  const show = (id: string | null, busy: boolean, server: string[]) =>
    React.act(async () => root.render(React.createElement(Probe, { id, busy, server })));
  try {
    await show("a", false, []);
    await show("a", false, ["a"]);
    assert.deepEqual(reloads, []);
    await show("a", false, []);
    assert.deepEqual(reloads, ["a"]);
    // A turn this tab runs ends through its own stream: no read.
    await show("a", true, ["a"]);
    await show("a", true, []);
    assert.deepEqual(reloads, ["a"]);
    // A chat not on view is not read.
    await show("a", false, ["b"]);
    await show("a", false, []);
    assert.deepEqual(reloads, ["a"]);
  } finally {
    await React.act(async () => root.unmount());
  }
});

test("the chat on view is read again when its saved time moves with no turn in this tab", async () => {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  const reloads: string[] = [];
  const reload = (id: string) => reloads.push(id);
  const idle = new Set<string>();
  const working = new Set(["a"]);
  type Rows = { id: string; updatedAt: string }[];
  function Probe(p: { id: string; busy: boolean; server: Set<string>; rows: Rows; savedAt: string | null }) {
    useReloadOnServerTurn(p.id, p.busy, p.server, p.rows, p.savedAt, reload);
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  const time = (n: number) => new Date(Date.UTC(2026, 0, 1, 0, 0, n)).toISOString();
  const show = (id: string, busy: boolean, shown: number | null, a: number, b = 1, server = idle) => {
    const rows: Rows = [
      { id: "a", updatedAt: time(a) },
      { id: "b", updatedAt: time(b) },
    ];
    const savedAt = shown === null ? null : time(shown);
    return React.act(async () => root.render(React.createElement(Probe, { id, busy, rows, savedAt, server })));
  };
  try {
    await show("a", false, 1, 1);
    // A list read that is older than the messages on view.
    await show("a", false, 2, 1);
    assert.deepEqual(reloads, []);
    // A short turn that no list read saw running. One time brings one read, also when that read fails.
    await show("a", false, 2, 3);
    await show("a", false, 2, 3);
    assert.deepEqual(reloads, ["a"]);
    // This tab's own turn, then a write that the first list read after it brings.
    await show("a", true, 2, 4);
    assert.deepEqual(reloads, ["a"]);
    await show("a", false, 4, 4);
    assert.deepEqual(reloads, ["a"]);
    await show("a", false, 4, 5);
    assert.deepEqual(reloads, ["a", "a"]);
    // A chat with no known time has nothing to compare.
    await show("b", false, null, 5, 9);
    assert.deepEqual(reloads, ["a", "a"]);
    // A running server turn that saves is read once, at its end.
    await show("a", false, 5, 5, 9);
    await show("a", false, 5, 6, 9, working);
    assert.deepEqual(reloads, ["a", "a"]);
    await show("a", false, 5, 7, 9);
    assert.deepEqual(reloads, ["a", "a", "a"]);
  } finally {
    await React.act(async () => root.unmount());
  }
});
