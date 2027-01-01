import assert from "node:assert/strict";
import { test } from "node:test";
import type { Context } from "../src/context.ts";
import { openLocalChat, startSidecar, type LocalChat, type Sidecar } from "../src/index.ts";
import { WS_METHODS, type T3WrappedReport } from "../src/t3.ts";
import { createWrapped, toReport } from "../src/wrapped.ts";
import { makeBaseDir, sidecarOptions } from "./harness.ts";

const model = (name: string) => ({ name, icon: "codex" }) as never;

test("the parts of a full year keep their numbers and lose their chat ids", () => {
  const report = toReport({
    year: 2026, prompts: 40, settledThreads: 7, daily: [{ day: "2026-03-01", prompts: 40 }], peakAgents: 3, title: "airTrafficController",
    families: [{ start: "2026-03-01", shares: { claude: 0.75, codex: 0.25 } }, { start: "2026-04-01", shares: null }],
    launches: [{ model: model("A"), launchedAt: 0, triedAt: 5_400_000 }],
    mainModel: { ranking: [{ model: model("A"), days: 9 }] },
    spend: { since: "2026-01-02", totalUsd: 5, models: [{ model: model("A"), usd: 4 }], restUsd: 1 },
    handoffs: [{ from: model("A"), to: model("B"), tasks: 2 }],
    hours: { prompts: Array(24).fill(1), busiest: 4, quiet: { from: 1, length: 5 } },
    away: { startedAt: 1, endedAt: 9, agentHours: 2, spans: [{ threadId: "secret", startedAt: 1, endedAt: 5 }] },
    longestThread: { threadId: "secret", prompts: 12, days: [{ day: "2026-03-01", prompts: 12 }] },
    workday: { day: "2026-03-01", agentHours: 30, threads: [{ threadId: "secret", hours: 20 }, { threadId: "secret", hours: 10 }] },
    comparedFrom: "2026-11-22", comparedTo: "2026-12-21", rankings: [],
  } as unknown as T3WrappedReport);
  assert.deepEqual(report, {
    year: 2026, prompts: 40, chatsDone: 7, daily: [{ day: "2026-03-01", prompts: 40 }], peakAgents: 3, title: "controller",
    families: [{ start: "2026-03-01", shares: { claude: 0.75, codex: 0.25 } }, { start: "2026-04-01", shares: null }],
    launches: [{ model: "A", hours: 1.5 }],
    mainModels: [{ model: "A", days: 9 }],
    spend: { since: "2026-01-02", totalUsd: 5, models: [{ model: "A", usd: 4 }], restUsd: 1 },
    handoffs: [{ from: "A", to: "B", tasks: 2 }],
    hours: { prompts: Array(24).fill(1), quiet: { from: 1, length: 5 } },
    away: { start: 1, end: 9, agentHours: 2, runs: [{ start: 1, end: 5 }] },
    longestChat: { prompts: 12, days: [{ day: "2026-03-01", prompts: 12 }] },
    workday: { day: "2026-03-01", agentHours: 30, chats: [20, 10] },
  });
  assert.ok(!JSON.stringify(report).includes("secret"));
});

test("the places among other people come with the compared days", async () => {
  // 60 prompts after midnight, two days after the first compared day.
  const at = Date.parse("2026-11-24T01:00:00.000Z");
  const prompts = Array.from({ length: 60 }, (_, i) => ({ t: 0, at: at + i * 60_000, f: "claude", m: 0 }));
  const connection = { call: async (tag: string) => {
    if (tag === WS_METHODS.serverGetWrappedHistory) return { ...history, prompts, spend: { since: at, items: [] } };
    throw new Error("no");
  } };
  const report = await createWrapped({ connection } as unknown as Context).read("UTC");
  assert.deepEqual(report.compared, { from: "2026-11-22", to: "2026-12-21" });
  const night = report.rankings?.find(({ stat }) => stat === "night");
  assert.equal(night?.value, 1);
  assert.ok(night.topPercent <= 10 && night.typical < 1);
  assert.equal(report.title, "night_shift");

  const spend = { since: "2026-01-02", totalUsd: 5, models: [], restUsd: 5, recentUsd: 5, topPercent: 0.4 };
  const placed = toReport({ daily: [], rankings: [], title: "regular", comparedFrom: "a", comparedTo: "b", startedBeforePercent: 75, spend } as unknown as T3WrappedReport);
  assert.equal(placed.startedBeforePercent, 75);
  assert.equal(placed.spend?.topPercent, 0.4);
  assert.deepEqual(placed.compared, { from: "a", to: "b" });
});

test("a failed read stays a failure", async () => {
  const connection = { call: async (tag: string) => { assert.equal(tag, WS_METHODS.serverGetWrappedHistory); throw new Error("no"); } };
  await assert.rejects(createWrapped({ connection } as unknown as Context).read("UTC"), /no/);
});

const HOUR = 3_600_000;
const start = Date.parse("2026-11-02T08:00:00.000Z");
/** 25 prompts of one chat, whose turns cost 40 dollars. */
const history = {
  threads: ["chat"], models: [{ name: "Opus", family: "claude" }],
  prompts: Array.from({ length: 25 }, (_, i) => ({ t: 0, at: start + i * HOUR, f: "claude", m: 0 })),
  settled: [], turns: [], tasks: [],
  spend: { since: start, items: [{ t: 0, m: 0, d: "claudeAgent", usd: 40 }] },
};
const usage = (source: object = {}, more: object = {}) => ({
  contractVersion: 6,
  buckets: [{ day: "2026-11-02", provider: "claude", model: "opus", sourcePath: "/h", costUsd: 100, t3CostUsd: 40, sessions: 1 }],
  sources: [{ fingerprint: { hostId: "h", provider: "claude", resolvedHomePath: "/h", volumeId: "1" }, status: "ok", ...source }],
  ...more,
});

function engine(answer: () => unknown, access: Record<string, { driver: string; usageAccess?: string }> = { claudeAgent: { driver: "claudeAgent", usageAccess: "allowed" } }) {
  const calls: Array<{ tag: string; input: unknown }> = [];
  const connection = {
    call: async (tag: string, input: unknown) => {
      calls.push({ tag, input });
      if (tag === WS_METHODS.serverGetWrappedHistory) return history;
      if (tag === WS_METHODS.serverGetUsageSummary) return answer();
      assert.equal(tag, WS_METHODS.serverGetConfig);
      return {
        environment: { environmentId: "here" }, settings: { providerInstances: access },
        providers: Object.keys(access).map((instanceId) => ({ instanceId, enabled: true })),
      };
    },
  };
  return { calls, wrapped: createWrapped({ connection } as unknown as Context, 30) };
}

test("the spend of all tools comes from the history that the user allowed", async () => {
  const { calls, wrapped } = engine(() => usage());
  assert.deepEqual((await wrapped.read("UTC")).allTools, { totalUsd: 100, ownUsd: 40, complete: true });
  assert.deepEqual(calls.at(-1)?.input, { sinceDay: "2026-11-02", untilDay: "2026-12-21", timeZone: "UTC" });
});

test("an agent without permission makes the amount a least one", async () => {
  const { wrapped } = engine(() => usage(), {
    claudeAgent: { driver: "claudeAgent", usageAccess: "allowed" }, codex: { driver: "codex", usageAccess: "denied" },
  });
  assert.equal((await wrapped.read("UTC")).allTools?.complete, false);
  const asked = engine(() => usage({}, { accessRequests: [{ instanceId: "codex" }] }), {
    claudeAgent: { driver: "claudeAgent", usageAccess: "allowed" }, codex: { driver: "codex" },
  });
  assert.equal((await asked.wrapped.read("UTC")).allTools?.complete, false);
});

test("a failed, late, half or empty usage read leaves out one part and keeps the year", async () => {
  for (const answer of [
    () => Promise.reject(new Error("no")),
    () => new Promise(() => {}),
    () => usage({ refreshing: true }),
    () => ({ contractVersion: 6, buckets: [], sources: [] }),
  ]) {
    const report = await engine(answer).wrapped.read("UTC");
    assert.equal(report.prompts, 25);
    assert.equal(report.allTools, undefined);
  }
});

test("the use of a Cursor account counts after the user allowed T3 to read it", async () => {
  const { calls, wrapped } = engine(() => usage(), { cursor: { driver: "cursor", usageAccess: "allowed" } });
  assert.ok((await wrapped.read("UTC")).allTools);
  assert.ok(calls.some(({ tag }) => tag === WS_METHODS.serverGetUsageSummary));
});

const linkOf = (environmentId: string, more: object = {}) => ({ environmentId, label: `The ${environmentId}`, access: "full-access", status: "reachable", ...more });

/** This computer with links. Each linked computer answers with its own history, or fails. */
function several(links: ReturnType<typeof linkOf>[], linked: Record<string, () => unknown>, providerInstances: Record<string, { driver: string; usageAccess: string }> = { claudeAgent: { driver: "claudeAgent", usageAccess: "allowed" } }) {
  const opened: string[] = [];
  const answers = (environmentId: string, ownHistory: () => unknown, sourcePath: string) => ({
    call: async (tag: string) => {
      if (tag === WS_METHODS.serverGetWrappedHistory) return ownHistory();
      if (tag === WS_METHODS.peerLinksList) return { links };
      if (tag === WS_METHODS.serverGetUsageSummary) {
        if (!Object.values(providerInstances).some((one) => one.usageAccess === "allowed")) return usage({}, { buckets: [], sources: [] });
        const [bucket] = usage().buckets;
        const [source] = usage().sources;
        return { contractVersion: 6, buckets: [{ ...bucket, sourcePath }], sources: [{ ...source, fingerprint: { ...source!.fingerprint, hostId: environmentId, resolvedHomePath: sourcePath } }] };
      }
      return {
        environment: { environmentId, label: `The ${environmentId}` }, settings: { providerInstances },
        providers: [{ instanceId: "claudeAgent", enabled: true }],
      };
    },
  });
  const open = async (environmentId: string) => {
    opened.push(environmentId);
    return { connection: answers(environmentId, linked[environmentId]!, `/${environmentId}`) };
  };
  return { opened, wrapped: createWrapped({ connection: answers("here", () => history, "/here") } as unknown as Context, 30, open as never) };
}
const historyOf = (chat: string) => ({ ...history, threads: [chat] });

test("without other tools the year compares the computers, most spend first", async () => {
  const none = { claudeAgent: { driver: "claudeAgent", usageAccess: "denied" } };
  const { wrapped } = several([linkOf("office")], { office: () => ({ ...historyOf("other chat"), spend: { ...history.spend, items: [{ t: 0, m: 0, d: "claudeAgent", usd: 60 }] } }) }, none);
  const report = await wrapped.read("UTC");
  assert.equal(report.allTools, undefined);
  assert.deepEqual(report.byComputer, [{ name: "The office", usd: 60 }, { name: "The here", usd: 40 }]);
  assert.equal((await several([], {}, none).wrapped.read("UTC")).byComputer, undefined);
});

test("the year adds up the chats and the spend of each linked computer", async () => {
  const { opened, wrapped } = several([linkOf("office")], { office: () => historyOf("other chat") });
  const report = await wrapped.read("UTC");
  assert.deepEqual(opened, ["office"]);
  assert.equal(report.prompts, 50);
  assert.equal(report.spend?.totalUsd, 80);
  assert.deepEqual(report.allTools, { totalUsd: 200, ownUsd: 80, complete: true });
  assert.deepEqual(report.computers, { read: 2, missing: [] });
  assert.equal(report.byComputer, undefined);
});

test("a chat that moved between two computers counts once", async () => {
  const report = await several([linkOf("office")], { office: () => history }).wrapped.read("UTC");
  assert.equal(report.prompts, 25);
  assert.equal(report.spend?.totalUsd, 40);
});

test("a linked computer that cannot be read is named, and the rest of the year stays", async () => {
  const { opened, wrapped } = several(
    [linkOf("office"), linkOf("slow"), linkOf("old"), linkOf("reader", { access: "read-only" }), linkOf("off", { status: "unreachable" })],
    { office: () => historyOf("other chat"), slow: () => new Promise(() => {}), old: () => Promise.reject(new Error("no")) },
  );
  const report = await wrapped.read("UTC");
  assert.deepEqual(opened.sort(), ["office", "old", "slow"]);
  assert.equal(report.prompts, 50);
  assert.equal(report.computers?.read, 2);
  assert.deepEqual([...report.computers!.missing].sort(), ["The off", "The old", "The reader", "The slow"]);
  // More was spent on the computers that were not read.
  assert.equal(report.allTools?.complete, false);
});

test("the spend of the last 30 days counts only the turns of those days", async () => {
  const day = (at: string) => Date.parse(`${at}T00:00:00.000Z`);
  const byDay = [[0, day("2026-11-02"), 33], [0, day("2026-12-10"), 7]];
  const { wrapped } = several([linkOf("office")], { office: () => historyOf("other chat") });
  assert.equal((await wrapped.read("UTC")).spend?.recentUsd, undefined);
  const recent = several([linkOf("office")], { office: () => ({ ...historyOf("other chat"), spend: { ...history.spend, byDay } }) });
  assert.equal((await recent.wrapped.read("UTC")).spend?.recentUsd, 7);
});

test("two engines: only a link with full access opens the year of the other computer", { timeout: 240_000 }, async () => {
  const sidecars: Sidecar[] = [];
  const chats: LocalChat[] = [];
  try {
    for (let index = 0; index < 3; index++) {
      const sidecar = await startSidecar(sidecarOptions(makeBaseDir()));
      sidecars.push(sidecar);
      chats.push(await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken }));
    }
    const [here] = chats as [LocalChat];
    assert.equal((await here.wrapped.read("UTC")).computers, undefined);
    const link = async (index: number, access: "full-access" | "read-only") =>
      here.computerLinks.connect((await chats[index]!.computerLinks.invite({ address: sidecars[index]!.httpBaseUrl, access })).code);
    await link(1, "full-access");
    const reader = await link(2, "read-only");
    assert.deepEqual((await here.wrapped.read("UTC")).computers, { read: 2, missing: [reader.name] });
  } finally {
    for (const chat of chats) await chat.close();
    for (const sidecar of sidecars) await sidecar.stop();
  }
});
