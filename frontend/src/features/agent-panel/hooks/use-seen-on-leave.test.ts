import assert from "node:assert/strict";
import { test, type TestContext } from "node:test";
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

type StepState = "waiting" | "active" | "done" | "skipped" | "failed";

/**
 * Mount `useFollowStartSteps` on mocked timers.
 *
 * Args:
 *   t: The running test, which owns the timers and the cleanup.
 *   read: Answers one read of the chat.
 */
function followProbe(t: TestContext, read: () => Promise<boolean> = async () => true) {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  t.mock.timers.enable({ apis: ["setInterval", "setTimeout"] });
  for (const name of ["setInterval", "clearInterval", "setTimeout", "clearTimeout"] as const)
    dom.window[name] = globalThis[name] as never;
  const reloads: string[] = [];
  const reload = (id: string) => {
    reloads.push(id);
    return read();
  };
  function Probe(p: { id: string; busy: boolean; server: string[]; states?: StepState[] }) {
    const ids = ["sandbox", "setup"] as const;
    const steps = p.states?.map((state, i) => ({ id: ids[i]!, state }));
    useFollowStartSteps(p.id, p.busy, new Set(p.server), steps, reload);
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  let mounted = true;
  const unmount = async () => {
    if (mounted) await React.act(async () => root.unmount());
    mounted = false;
  };
  t.after(unmount);
  return {
    show: (id: string, busy: boolean, server: string[], ...states: StepState[]) =>
      React.act(async () =>
        root.render(
          React.createElement(Probe, {
            id,
            busy,
            server,
            states: states.length ? states : undefined,
          }),
        ),
      ),
    /** The chats read in the next seconds. */
    reads: async (seconds: number) => {
      reloads.length = 0;
      for (let i = 0; i < seconds; i++) {
        t.mock.timers.tick(1_000);
        // A read answers between two ticks.
        for (let turn = 0; turn < 5; turn++) await Promise.resolve();
      }
      return [...reloads];
    },
    reloads,
    unmount,
  };
}

test("a tab that does not stream the turn follows the sandbox start until it ends", async (t) => {
  const { show, reads, reloads } = followProbe(t);
  // A turn that another tab starts is read once, so its message and steps show.
  await show("a", false, []);
  await show("a", false, ["a"]);
  assert.deepEqual(reloads, ["a"]);
  await show("a", false, ["a"], "active", "waiting");
  assert.deepEqual(await reads(3), ["a"]);
  await show("a", false, ["a"], "done", "active");
  assert.deepEqual(await reads(3), ["a"]);
  await show("a", false, ["a"], "done", "skipped");
  assert.deepEqual(await reads(60), []);
  // The server works no more, or this tab streams the turn itself.
  await show("a", false, [], "done", "active");
  assert.deepEqual(await reads(60), []);
  await show("a", true, ["a"], "done", "active");
  assert.deepEqual(await reads(60), []);
  // Opening a chat reads it already.
  reloads.length = 0;
  await show("b", false, ["b"]);
  assert.deepEqual(reloads, []);
});

test("a first read with no steps does not end the follow", async (t) => {
  const { show, reads } = followProbe(t);
  await show("a", false, ["a"]);
  assert.ok((await reads(15)).length > 0);
  await show("a", false, ["a"], "active", "waiting");
  assert.deepEqual(await reads(3), ["a"]);
});

test("an old failed step does not hide a new start", async (t) => {
  const { show, reads } = followProbe(t);
  await show("a", false, ["a"], "done", "failed");
  assert.ok((await reads(15)).length > 0);
  await show("a", false, ["a"], "active", "waiting");
  assert.deepEqual(await reads(3), ["a"]);
  await show("a", false, ["a"], "done", "done");
  assert.deepEqual(await reads(60), []);
});

test("the finished steps of an earlier turn do not end the follow of a new one", async (t) => {
  let works = false;
  const { show, reads } = followProbe(t, async () => works);
  await show("a", false, [], "done", "done");
  // The first read of the new turn fails, so the earlier reply is still the last message.
  await show("a", false, ["a"], "done", "done");
  assert.ok((await reads(15)).length > 0);
  // Once a read works, the steps on view are of this turn.
  works = true;
  assert.deepEqual(await reads(12), ["a"]);
  assert.deepEqual(await reads(60), []);
});

test("a turn that ends with no steps ends the reads", async (t) => {
  const { show, reads } = followProbe(t);
  await show("a", false, ["a"]);
  assert.ok((await reads(15)).length > 0);
  await show("a", false, []);
  assert.deepEqual(await reads(60), []);
});

test("a chat switch and an unmount leave no read behind", async (t) => {
  let answer = (_ok: boolean) => {};
  const { show, reads, unmount } = followProbe(
    t,
    () => new Promise<boolean>((resolve) => (answer = resolve)),
  );
  await show("a", false, ["a", "b"]);
  // One slow read: no second one starts before it answers.
  assert.deepEqual(await reads(60), ["a"]);
  await show("b", false, ["a", "b"]);
  answer(true);
  assert.deepEqual(await reads(60), ["b"]);
  await show("c", false, ["a", "b"]);
  answer(true);
  assert.deepEqual(await reads(60), []);
  await show("a", false, ["a", "b"]);
  assert.deepEqual(await reads(60), ["a"]);
  await unmount();
  answer(true);
  assert.deepEqual(await reads(60), []);
});

test("a failed read is tried again", async (t) => {
  const { show, reads } = followProbe(t, async () => false);
  await show("a", false, ["a"], "active", "waiting");
  assert.ok((await reads(30)).length > 1);
});

test("a long setup is read less and less often", async (t) => {
  const { show, reads } = followProbe(t);
  await show("a", false, ["a"], "done", "active");
  const first = (await reads(60)).length;
  const later = (await reads(60)).length;
  assert.ok(first >= 5 && first <= 7, `${first} reads in the first minute`);
  assert.equal(later, 5);
});
