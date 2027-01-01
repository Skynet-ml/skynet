/** The sleep switch reaches T3's own setting. No agent works here, so T3 starts no hold on the sleep. */
import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { T3Connection } from "../src/connection.ts";
import type { Context } from "../src/context.ts";
import type { Sidecar } from "../src/index.ts";
import { createKeepAwake } from "../src/keep-awake.ts";
import { WS_METHODS } from "../src/t3.ts";
import { createForceStop } from "../src/turns.ts";
import { startTestSidecar } from "./harness.ts";

let sidecar: Sidecar;
let connection: T3Connection;
before(async () => {
  ({ sidecar } = await startTestSidecar());
  connection = await T3Connection.connect({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
});
after(async () => {
  await connection?.close();
  await sidecar?.stop();
});

const saved = async () => (await connection.call(WS_METHODS.serverGetConfig, {})).settings.keepAwakeWhileAgentsWork;

test("T3 keeps the switch, and refuses another value", async () => {
  const keepAwake = createKeepAwake({ connection } as Context);
  assert.equal(await saved(), true);
  await keepAwake.set(false);
  assert.equal(await saved(), false);
  await assert.rejects(keepAwake.set("yes" as never), { code: "invalid" });
  assert.equal(await saved(), false);
  await keepAwake.set(true);
  assert.equal(await saved(), true);
});

test("T3 follows the background level, and an own level keeps its numbers", async () => {
  const keepAwake = createKeepAwake({ connection } as Context);
  const balanced = await keepAwake.activity();
  assert.equal(balanced.level, "balanced");
  assert.equal(balanced.accountCheckSeconds, 300);
  const saver = await keepAwake.setActivity({ level: "battery-saver" });
  assert.deepEqual([saver.level, saver.gitFetchSeconds, saver.accountCheckSeconds], ["battery-saver", 0, 900]);
  const own = { level: "custom", policy: "performance", gitFetchSeconds: 45, accountCheckSeconds: 120, powerCheckSeconds: 60, idlePowerCheckSeconds: 240,
    pauseWhenLocked: false, pauseOnLowPower: true, pauseOnClientLowPower: false, pauseOnBattery: true } as const;
  assert.deepEqual(await keepAwake.setActivity(own), own);
  assert.deepEqual(await keepAwake.activity(), own);
  assert.deepEqual(await keepAwake.setActivity({ level: "balanced" }), balanced);
});

test("T3 knows the open window and the folders that it shows, and reads the report", async () => {
  const sent: unknown[] = [];
  const watchedFolders = new Map([["/work/app", 1]]);
  const spy = { call: (tag: never, input: never) => (sent.push(input), connection.call(tag, input)) };
  const keepAwake = createKeepAwake({ connection: spy, watchedFolders } as unknown as Context);
  // T3 refuses a report that it cannot read, so an answer is the check of the form.
  await keepAwake.seen({ window: "w1", visible: true, focused: true, active: false });
  const { observedAt, ...rest } = sent[0] as { observedAt: unknown };
  assert.ok(observedAt);
  assert.deepEqual(rest, {
    clientId: "w1", clientKind: "web", visible: true, focused: true, recentlyInteracted: false,
    scopes: [{ type: "provider-status" }, { type: "vcs-status", cwd: "/work/app" }], ttlMs: 120_000,
  });
  for (const lowPower of [true, false]) await keepAwake.seen({ window: "w1", visible: true, focused: true, active: false, lowPower });
  assert.deepEqual(sent.slice(1).map((report) => (report as { lowPowerMode: string }).lowPowerMode), ["true", "false"]);
});

test("a stop of T3 is reported, with the load only when it was too high", async () => {
  const read = (lastEventLoopStall?: object) =>
    createKeepAwake({ connection: { call: async () => ({ lastEventLoopStall }) } } as unknown as Context).lastFreeze();
  assert.equal(await read(), null);
  const stall = { detectedAt: "2026-01-01T00:00:00.000Z", durationMs: 7_400, cpuCount: 8 };
  assert.deepEqual(await read({ ...stall, loadAverage: 20.4 }), { at: stall.detectedAt, seconds: 7, load: 20, cores: 8 });
  assert.equal((await read({ ...stall, loadAverage: 3 }))?.load, null);
  assert.equal((await read(stall))?.load, null);
});

test("the load names the problems, the heaviest agents and the chats that make the computer slow", async () => {
  const calm = { memory: "none", cpu: "none", io: "none", disk: "none", diskFreeBytes: null, heaviestAgents: [] };
  let hostPressure: object | undefined = calm;
  const keepAwake = createKeepAwake({ connection: { call: async () => ({ hostPressure }) } } as unknown as Context);
  assert.equal(await keepAwake.load(), null);
  const agents = [
    { threadId: "c1", agent: "claude", memoryBytes: 900, cpuCores: 2 },
    { threadId: null, agent: "codex", memoryBytes: 300, cpuCores: null },
  ];
  const heaviest = [{ chatId: "c1", agent: "claude", memoryBytes: 900, cpuCores: 2 }, { chatId: null, agent: "codex", memoryBytes: 300, cpuCores: null }];
  // macOS warns before the memory is severe, and has its own start time.
  hostPressure = { ...calm, memory: "elevated", disk: "severe", diskFreeBytes: 5, heaviestAgents: agents, macOSMemory: { since: 10, agentBytes: 1200 }, severeSince: { disk: 20 } };
  assert.deepEqual(await keepAwake.load(), {
    problems: [{ kind: "memory", since: 10 }, { kind: "disk", since: 20 }],
    diskFreeBytes: 5, agentsMemoryBytes: 1200, rankedBy: "memory", agents: heaviest, heavyChats: ["c1"],
  });
  hostPressure = { ...calm, cpu: "severe", heaviestAgents: agents };
  assert.deepEqual(await keepAwake.load(), {
    problems: [{ kind: "cpu", since: null }], diskFreeBytes: null, agentsMemoryBytes: null, rankedBy: "cpu", agents: heaviest, heavyChats: ["c1"],
  });
  // Busy is not a problem yet.
  hostPressure = { ...calm, cpu: "elevated", heaviestAgents: agents };
  assert.equal(await keepAwake.load(), null);
});

test("a force stop without a turn stops what the chat runs now", async () => {
  const sent: unknown[] = [];
  const connection = { call: async (_tag: string, input: unknown) => (sent.push(input), { outcome: "killed", sharedWithThreadIds: [] }) };
  const { forceStop } = createForceStop({ connection } as unknown as Context);
  assert.deepEqual(await forceStop("c1"), { outcome: "killed", sharedWith: 0 });
  await forceStop("c1", "t1");
  assert.deepEqual(sent, [{ threadId: "c1" }, { threadId: "c1", runId: "t1" }]);
});
