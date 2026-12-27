import assert from "node:assert/strict";
import { test, type TestContext } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

const {
  useFollowStartSteps,
  useOneReadAtATime,
  useReloadOnServerTurn,
  useResyncOnTurnEnd,
  useSeenOnLeave,
} = await import("./use-seen-on-leave.ts");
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

/** One listed chat: idle, or working with the mark of its sandbox start, if one starts. */
const listed = (id: string, activity: "idle" | "working", startMark: string | null = null) => ({
  id,
  activity,
  startMark,
  updatedAt: "1",
});

/**
 * Mount the hooks that read the chat on view, wired as in the panel.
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
  const open = { now: 0, most: 0 };
  const reload = async (id: string) => {
    reloads.push(id);
    open.most = Math.max(open.most, ++open.now);
    try {
      return await read();
    } finally {
      open.now--;
    }
  };
  function Probe(p: { id: string; busy: boolean; rows: ReturnType<typeof listed>[] }) {
    const readOnce = useOneReadAtATime(reload);
    const working = React.useMemo(
      () => new Set(p.rows.filter((r) => r.activity === "working").map((r) => r.id)),
      [p.rows],
    );
    useReloadOnServerTurn(p.id, p.busy, working, p.rows, null, readOnce);
    useFollowStartSteps(p.id, p.busy, p.rows, readOnce);
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  t.after(() => React.act(async () => root.unmount()));
  return {
    /** Show a chat after one list read, and return the chats that this read again. */
    list: async (id: string, busy: boolean, ...rows: ReturnType<typeof listed>[]) => {
      reloads.length = 0;
      await React.act(async () => root.render(React.createElement(Probe, { id, busy, rows })));
      return [...reloads];
    },
    /** The chats read in an hour with no list read. */
    hour: async () => {
      reloads.length = 0;
      await React.act(async () => t.mock.timers.tick(3_600_000));
      return [...reloads];
    },
    settle: (answer: () => void) => React.act(async () => answer()),
    reloads,
    open,
  };
}

test("a turn with no sandbox is read at its start and its end only", async (t) => {
  const { list, hour } = followProbe(t);
  assert.deepEqual(await list("a", false, listed("a", "idle")), []);
  assert.deepEqual(await list("a", false, listed("a", "working")), ["a"]);
  for (let i = 0; i < 20; i++) assert.deepEqual(await list("a", false, listed("a", "working")), []);
  assert.deepEqual(await hour(), []);
  assert.deepEqual(await list("a", false, listed("a", "idle")), ["a"]);
});

test("a tab that does not stream the turn reads the chat once for each new mark", async (t) => {
  const { list, hour } = followProbe(t);
  await list("a", false, listed("a", "idle"));
  // No step yet, a step, a failed step, and the retry.
  for (const mark of [null, "7:active", "7:failed", "7:again", "7:done"]) {
    assert.deepEqual(await list("a", false, listed("a", "working", mark)), ["a"], `${mark}`);
    assert.deepEqual(await list("a", false, listed("a", "working", mark)), [], `${mark} again`);
    // With no list read, as in a hidden tab, the chat is not read.
    assert.deepEqual(await hour(), []);
  }
  assert.deepEqual(await list("a", false, listed("a", "idle")), ["a"]);
  assert.deepEqual(await list("a", false, listed("a", "idle")), []);
});

test("a first read that comes too early is corrected by the new turn's mark", async (t) => {
  const { list } = followProbe(t);
  await list("a", false, listed("a", "working", "7:done"));
  await list("a", false, listed("a", "idle"));
  // The turn works before its message is saved, so the row still shows the turn before it.
  assert.deepEqual(await list("a", false, listed("a", "working", "7:done")), ["a"]);
  assert.deepEqual(await list("a", false, listed("a", "working")), ["a"]);
  assert.deepEqual(await list("a", false, listed("a", "working", "9:done")), ["a"]);
});

test("a failed read is tried again at the next list read, until one works", async (t) => {
  let works = false;
  const { list, hour } = followProbe(t, async () => works);
  await list("a", false, listed("a", "idle"));
  assert.deepEqual(await list("a", false, listed("a", "working")), ["a"]);
  assert.deepEqual(await hour(), []);
  assert.deepEqual(await list("a", false, listed("a", "working", "7:active")), ["a"]);
  works = true;
  assert.deepEqual(await list("a", false, listed("a", "working", "7:active")), ["a"]);
  assert.deepEqual(await list("a", false, listed("a", "working", "7:active")), []);
});

test("two reads of a chat never run at once, and a change during a read is not lost", async (t) => {
  const answers: ((ok: boolean) => void)[] = [];
  const { list, settle, reloads, open } = followProbe(
    t,
    () => new Promise<boolean>((resolve) => answers.push(resolve)),
  );
  await list("a", false, listed("a", "idle"));
  assert.deepEqual(await list("a", false, listed("a", "working")), ["a"]);
  // A slow read is not asked for again.
  assert.deepEqual(await list("a", false, listed("a", "working")), []);
  // Two changes and the end of the turn come during the read: one more read shows them all.
  await list("a", false, listed("a", "working", "7:active"));
  await list("a", false, listed("a", "working", "7:done"));
  await list("a", false, listed("a", "idle"));
  assert.deepEqual(reloads, []);
  await settle(() => answers[0]!(true));
  assert.deepEqual(reloads, ["a"]);
  // Another chat does not wait for this one.
  assert.deepEqual(await list("b", false, listed("b", "working", "8:active")), ["b"]);
  await settle(() => answers.forEach((answer) => answer(true)));
  assert.deepEqual(reloads, ["b"]);
  assert.equal(answers.length, 3);
  // Chat "a" has one read open and chat "b" one.
  assert.equal(open.most, 2);
});

test("the tab that streams the turn does not read it, also not when its stream ends", async (t) => {
  const { list } = followProbe(t);
  await list("a", true, listed("a", "working"));
  assert.deepEqual(await list("a", true, listed("a", "working", "7:done")), []);
  // The row is of the last list read, so it still shows the turn.
  assert.deepEqual(await list("a", false, listed("a", "working", "7:done")), []);
});

test("a chat that shows again is read only when its mark changed", async (t) => {
  const { list } = followProbe(t);
  const [a, b] = [listed("a", "working", "7:active"), listed("b", "working")];
  await list("a", false, a, b);
  assert.deepEqual(await list("b", false, a, b), []);
  assert.deepEqual(await list("a", false, a, b), []);
  await list("b", false, a, b);
  assert.deepEqual(await list("a", false, listed("a", "working", "7:done"), b), ["a"]);
});
