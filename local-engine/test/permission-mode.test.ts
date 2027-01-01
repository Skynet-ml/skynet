/** Which chats a change of the permission mode reaches. The connection is a fake, so no T3 server runs. */
import assert from "node:assert/strict";
import { test, type TestContext } from "node:test";
import { createTurns } from "../src/turns.ts";
import { LocalChatError } from "../src/types.ts";

const side = { id: "side", archivedAt: null, lineage: { sideChat: true, parentThreadId: "main" } };

test("a mode for one turn stays away from the side chats", async () => {
  const changed: string[] = [];
  const turns = createTurns({
    shell: { ready: async () => {}, threads: () => [side], thread: () => ({ runtimeMode: "full-access" }), until: async (test: () => unknown) => test() },
    connection: { command: async (command: { threadId: string }) => void changed.push(command.threadId) },
  } as never);
  await turns.setPermissionMode("main", "full-access", true);
  assert.deepEqual(changed, ["main"]);
  await turns.setPermissionMode("main", "full-access");
  assert.deepEqual(changed, ["main", "main", "side"]);
});

/** An engine that gives the chat `modes` in turn before the change of the caller, as another client does, and `later` before the next one. */
function engineWith(modes: string[], later: string[] = []) {
  const sent: string[] = [];
  let sequence = 0;
  let show: (item: unknown) => Promise<void>;
  let started: Promise<void>;
  const main = { id: "main", runtimeMode: modes[0] };
  const event = () => show({ kind: "event", sequence: ++sequence, event: { type: "thread.runtime-mode-updated", payload: { runtimeMode: main.runtimeMode } } });
  const turns = createTurns({
    shell: { thread: () => main, until: async (find: () => unknown) => { while (!find()) await new Promise((resolve) => setImmediate(resolve)); } },
    connection: {
      subscribe: (_tag: string, _input: unknown, onItem: typeof show) => {
        show = onItem;
        started = onItem({ kind: "snapshot", snapshotSequence: 0, projection: { thread: { ...main } } });
        return () => {};
      },
      command: async ({ runtimeMode }: { runtimeMode: string }) => {
        const items = (sent.length ? later : modes.slice(1)).concat(runtimeMode).map((mode) => () => { main.runtimeMode = mode; return event(); });
        sent.push(runtimeMode);
        // The connection gives the next item only after the handler of the one before ends.
        setImmediate(async () => { await started; for (const item of items) await item(); });
        return { sequence: sequence + items.length };
      },
    },
  } as never);
  return { turns, sent, main };
}

test("a stricter mode that another client sets just before the change comes back", async () => {
  for (const modes of [["full-access", "approval-required"], ["full-access", "auto", "approval-required"]]) {
    const { turns, sent, main } = engineWith(modes);
    await turns.setPermissionMode("main", "auto", true, "full-access");
    assert.deepEqual(sent, ["auto", "approval-required"]);
    assert.equal(main.runtimeMode, "approval-required");
  }
});

test("a still stricter mode that another client sets before the first one comes back wins", async () => {
  const { turns, main } = engineWith(["full-access", "auto-accept-edits"], ["approval-required"]);
  await turns.setPermissionMode("main", "auto", true, "full-access");
  assert.equal(main.runtimeMode, "approval-required");
});

test("the change tells the newest mode that another client set and that its caller did not see", async () => {
  const cases: Array<[string[], string[], string | null]> = [
    [["full-access"], [], null],
    [["full-access", "approval-required"], [], "approval-required"],
    [["full-access", "auto"], [], "auto"],
    [["approval-required", "full-access"], [], "full-access"],
    // The other client can also pick the mode of before again.
    [["full-access", "auto-accept-edits", "full-access"], [], "full-access"],
    [["full-access", "auto-accept-edits"], ["approval-required"], "approval-required"],
    [["full-access", "approval-required"], ["full-access"], "full-access"],
  ];
  for (const [modes, later, picked] of cases) {
    const { turns } = engineWith(modes, later);
    assert.equal(await turns.setPermissionMode("main", "auto", true, modes[0] as never), picked, JSON.stringify([modes, later]));
  }
  // The chat had another mode already when the change began.
  assert.equal(await engineWith(["full-access"]).turns.setPermissionMode("main", "auto", true, "approval-required"), "full-access");
});

test("a change ends with an error when the engine stops or tells nothing", async (context) => {
  context.mock.timers.enable({ apis: ["setTimeout"] });
  const snapshot = { kind: "snapshot", snapshotSequence: 0, projection: { thread: { runtimeMode: "full-access" } } };
  const answers = [async () => ({ sequence: 1 }), () => new Promise(() => {})];
  for (const [items, command] of [[[], answers[0]], [[snapshot], answers[0]], [[snapshot], answers[1]]] as const) {
    let stopped = false;
    const turns = createTurns({
      shell: {},
      connection: {
        subscribe: (_tag: string, _input: unknown, onItem: (item: unknown) => Promise<void>) => {
          for (const item of items) void onItem(item);
          return () => { stopped = true; };
        },
        command,
      },
    } as never);
    const change = assert.rejects(turns.setPermissionMode("main", "auto", true, "full-access"), { code: "disconnected" });
    await new Promise((resolve) => setImmediate(resolve));
    context.mock.timers.tick(10_000);
    await change;
    assert.equal(stopped, true);
  }
});

test("a change that replaces the expected mode, or a looser one, is sent once", async () => {
  for (const modes of [["approval-required"], ["approval-required", "full-access"]]) {
    const { turns, sent, main } = engineWith(modes);
    await turns.setPermissionMode("main", "auto", true, "approval-required");
    assert.deepEqual(sent, ["auto"]);
    assert.equal(main.runtimeMode, "auto");
  }
});

test("a change is refused when a lost connection hides the modes before it", async () => {
  const snapshot = { kind: "snapshot", snapshotSequence: 0, projection: { thread: { runtimeMode: "full-access" } } };
  const turns = createTurns({
    shell: {},
    connection: {
      subscribe: (_tag: string, _input: unknown, onItem: (item: unknown) => Promise<void>) => {
        void onItem(snapshot).then(() => onItem({ ...snapshot, snapshotSequence: 9 }));
        return () => {};
      },
      command: async () => ({ sequence: 1 }),
    },
  } as never);
  await assert.rejects(turns.setPermissionMode("main", "auto", true, "full-access"), { code: "disconnected" });
});

test("the change ends when the list of the chats shows the new mode", async () => {
  const main = { runtimeMode: "approval-required" };
  const shown = Promise.withResolvers<void>();
  const until = async (find: () => unknown) => {
    assert.equal(find(), undefined);
    await shown.promise;
    return find();
  };
  const turns = createTurns({ shell: { thread: () => main, until }, connection: { command: async () => {} } } as never);
  let done = false;
  const change = turns.setPermissionMode("main", "full-access", true).then(() => { done = true; });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(done, false);
  main.runtimeMode = "full-access";
  shown.resolve();
  await change;
});

/** An engine that keeps T3's receipts: a command id counts one time. While `held` is a list, a command waits there and has no answer. */
function engineWithReceipts(mode: string) {
  type Command = { commandId: string; runtimeMode: string };
  const receipts = new Map<string, number>();
  const main = { id: "main", runtimeMode: mode };
  const engine = { main, written: [] as string[], held: null as Command[] | null, beforeNext: () => {} };
  let sequence = 0;
  let show = (_item: unknown) => {};
  const apply = ({ commandId, runtimeMode }: Command) => {
    if (!receipts.has(commandId)) {
      main.runtimeMode = runtimeMode;
      engine.written.push(runtimeMode);
      receipts.set(commandId, ++sequence);
      show({ kind: "event", sequence, event: { type: "thread.runtime-mode-updated", payload: { runtimeMode } } });
    }
    return { sequence: receipts.get(commandId)! };
  };
  const turns = createTurns({
    shell: { thread: () => main, until: async (find: () => unknown) => assert.ok(find()) },
    connection: {
      subscribe: (_tag: string, _input: unknown, onItem: (item: unknown) => Promise<void>) => {
        const snapshot = { kind: "snapshot", snapshotSequence: sequence, projection: { thread: { ...main } } };
        let items = Promise.resolve().then(() => onItem(snapshot));
        show = (item) => void (items = items.then(() => onItem(item)));
        return () => { show = () => {}; };
      },
      command: async (command: Command) => {
        if (engine.held) return new Promise(() => void engine.held!.push(command));
        const { beforeNext } = engine;
        engine.beforeNext = () => {};
        beforeNext();
        return apply(command);
      },
    },
  } as never);
  return Object.assign(engine, { turns, apply, phone: (runtimeMode: string) => apply({ commandId: `phone:${sequence}`, runtimeMode }) });
}

/** Starts a change that gets no answer in 10 seconds, and gives its command, which can still arrive. */
async function changeWithoutAnswer(engine: ReturnType<typeof engineWithReceipts>, context: TestContext, change: () => Promise<unknown>) {
  context.mock.timers.enable({ apis: ["setTimeout"] });
  engine.held = [];
  const failed = assert.rejects(change(), { code: "disconnected" });
  await new Promise((resolve) => setImmediate(resolve));
  context.mock.timers.tick(10_000);
  await failed;
  const [late] = engine.held;
  engine.held = null;
  return late!;
}

for (const arrives of ["before the next change", "during the next change", "after the next change"]) {
  test(`Skynet's own change that arrives late, ${arrives}, is no pick of another client`, async (context) => {
    const engine = engineWithReceipts("full-access");
    const late = await changeWithoutAnswer(engine, context, () => engine.turns.setPermissionMode("main", "approval-required", true, "full-access"));
    if (arrives.startsWith("before")) engine.apply(late);
    if (arrives.startsWith("during")) engine.beforeNext = () => void engine.apply(late);
    assert.equal(await engine.turns.setPermissionMode("main", "auto", true, "full-access"), null);
    engine.apply(late);
    assert.equal(engine.main.runtimeMode, "auto");
  });
}

test("a pick of another client after the late change is still a pick", async (context) => {
  const engine = engineWithReceipts("approval-required");
  const late = await changeWithoutAnswer(engine, context, () => engine.turns.setPermissionMode("main", "full-access", true, "approval-required"));
  engine.apply(late);
  engine.phone("auto-accept-edits");
  assert.equal(await engine.turns.setPermissionMode("main", "auto", true, "full-access"), "auto-accept-edits");
  assert.equal(engine.main.runtimeMode, "auto-accept-edits");
});

test("a late change does not replace a newer pick of the user in Skynet", async (context) => {
  const engine = engineWithReceipts("approval-required");
  const late = await changeWithoutAnswer(engine, context, () => engine.turns.setPermissionMode("main", "full-access", true, "approval-required"));
  await engine.turns.setPermissionMode("main", "approval-required", true);
  engine.apply(late);
  assert.equal(engine.main.runtimeMode, "approval-required");
});

test("an error of a change tells whether the engine can have it", async (context) => {
  context.mock.timers.enable({ apis: ["setTimeout"] });
  const snapshot = { kind: "snapshot", snapshotSequence: 0, projection: { thread: { runtimeMode: "full-access" } } };
  const change = async (items: unknown[], command: () => Promise<unknown>) => {
    const turns = createTurns({
      shell: {},
      connection: {
        subscribe: (_tag: string, _input: unknown, onItem: (item: unknown) => Promise<void>) => {
          for (const item of items) void onItem(item);
          return () => {};
        },
        command,
      },
    } as never);
    const answer = turns.setPermissionMode("main", "auto", true, "full-access").then(() => assert.fail("no error"), (error: LocalChatError) => [error.code, error.reason]);
    await new Promise((resolve) => setImmediate(resolve));
    context.mock.timers.tick(10_000);
    return answer;
  };
  assert.deepEqual(await change([], async () => ({ sequence: 1 })), ["disconnected", "not_sent"]);
  assert.deepEqual(await change([snapshot], async () => { throw new LocalChatError("refused", "works"); }), ["refused", undefined]);
  assert.deepEqual(await change([snapshot], async () => { throw new LocalChatError("disconnected", "gone"); }), ["disconnected", undefined]);
  assert.deepEqual(await change([snapshot], async () => ({ sequence: 1 })), ["disconnected", undefined]);
});

test("a refusal after the first change is no refusal of the whole", async () => {
  const engine = engineWithReceipts("full-access");
  // The change replaces a stricter pick of a phone, and the engine then refuses to put the pick back.
  engine.beforeNext = () => {
    engine.phone("approval-required");
    engine.beforeNext = () => { throw new LocalChatError("refused", "works"); };
  };
  await assert.rejects(engine.turns.setPermissionMode("main", "auto", true, "full-access"), (error: LocalChatError) => error.code === "disconnected" && error.reason === undefined);
});
