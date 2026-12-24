import assert from "node:assert/strict";
import { test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

const { useFollowStartSteps, useReloadOnServerTurn, useResyncOnTurnEnd, useSeenOnLeave } =
  await import("./use-seen-on-leave.ts");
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
    useReloadOnServerTurn(id, busy, new Set(server), NO_ROWS, reload);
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
  function Probe(p: { id: string; busy: boolean; server: Set<string>; rows: Rows }) {
    useReloadOnServerTurn(p.id, p.busy, p.server, p.rows, reload);
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  const show = (id: string, busy: boolean, rows: Rows, server = idle) =>
    React.act(async () => root.render(React.createElement(Probe, { id, busy, rows, server })));
  const at = (a: string, b = "1"): Rows => [
    { id: "a", updatedAt: a },
    { id: "b", updatedAt: b },
  ];
  try {
    await show("a", false, at("1"));
    await show("a", false, at("1"));
    assert.deepEqual(reloads, []);
    // A short turn that no list read saw running.
    await show("a", false, at("2"));
    assert.deepEqual(reloads, ["a"]);
    // This tab's own turn: the first read after it brings the new time, not a reload.
    const during = at("2");
    await show("a", true, during);
    await show("a", false, during);
    await show("a", false, at("3"));
    assert.deepEqual(reloads, ["a"]);
    await show("a", false, at("4"));
    assert.deepEqual(reloads, ["a", "a"]);
    // A switch to another chat opens it through its own read.
    await show("b", false, at("4", "9"));
    assert.deepEqual(reloads, ["a", "a"]);
    // A running server turn that saves is read once, at its end.
    await show("a", false, at("4", "9"));
    await show("a", false, at("5", "9"), working);
    assert.deepEqual(reloads, ["a", "a"]);
    await show("a", false, at("6", "9"));
    assert.deepEqual(reloads, ["a", "a", "a"]);
  } finally {
    await React.act(async () => root.unmount());
  }
});

test("a tab that does not stream the turn follows the sandbox start until it ends", async (t) => {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  t.mock.timers.enable({ apis: ["setInterval"] });
  dom.window.setInterval = globalThis.setInterval as never;
  dom.window.clearInterval = globalThis.clearInterval as never;
  const reloads: string[] = [];
  const reload = (id: string) => reloads.push(id);
  type State = "active" | "done" | "failed";
  function Probe(p: { id: string; busy: boolean; server: string[]; state?: State }) {
    const steps = p.state && [{ id: "setup" as const, state: p.state }];
    useFollowStartSteps(p.id, p.busy, new Set(p.server), steps, reload);
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  const show = (id: string, busy: boolean, server: string[], state?: State) =>
    React.act(async () => root.render(React.createElement(Probe, { id, busy, server, state })));
  const reads = () => {
    reloads.length = 0;
    t.mock.timers.tick(3_000);
    return reloads.length;
  };
  try {
    // A turn that another tab starts is read once, so its message and steps show.
    await show("a", false, []);
    await show("a", false, ["a"]);
    assert.deepEqual(reloads, ["a"]);
    assert.equal(reads(), 0);
    await show("a", false, ["a"], "active");
    assert.equal(reads(), 1);
    assert.equal(reads(), 1);
    await show("a", false, ["a"], "done");
    assert.equal(reads(), 0);
    await show("a", false, ["a"], "failed");
    assert.equal(reads(), 0);
    // The server works no more, or this tab streams the turn itself.
    await show("a", false, [], "active");
    assert.equal(reads(), 0);
    await show("a", true, ["a"], "active");
    assert.equal(reads(), 0);
    // Opening a chat reads it already.
    reloads.length = 0;
    await show("b", false, ["b"]);
    assert.deepEqual(reloads, []);
  } finally {
    await React.act(async () => root.unmount());
  }
});
