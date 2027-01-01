import assert from "node:assert/strict";
import { test } from "node:test";
import type { CliUsageReport } from "./cli-usage.ts";
import { type EngineLimit, type EngineUsageAccount, lacksLimits, withEngineLimits } from "./engine-limits.ts";

const report = {
  generated_at: "2026-12-14T12:00:00+00:00",
  windows: [],
  clis: [
    { cli: "claude", last_used_at: null, windows: {}, quota: { status: "ok", windows: [{ window: "5h", used_percent: 40, resets_at: null }] } },
    {
      cli: "codex",
      last_used_at: null,
      windows: {},
      quota: { status: "unavailable", windows: [] },
      accounts: [
        { id: "first", name: null, quota: { status: "unavailable", windows: [] } },
        { id: "work", name: null, quota: { status: "loading", windows: [] } },
      ],
    },
  ],
} as unknown as CliUsageReport;
const limits: EngineLimit[] = [
  { account: "claude-code", kind: "session", label: "5 hours", modelIds: null, usedPercent: 99, resetsAt: null },
  { account: "codex-cli", kind: "session", label: "5 hours", modelIds: null, usedPercent: 12, resetsAt: "2026-12-14T15:00:00Z" },
  { account: "codex-cli", kind: "weekly", label: "Spark", modelIds: ["spark"], usedPercent: 7, resetsAt: null },
  { account: "codex-cli", kind: "weekly", label: "Weekly", modelIds: null, usedPercent: null, resetsAt: null },
];
const id = (provider: string, account?: string | null) =>
  account && account !== "first" ? `${provider}-${account}` : provider;

void test("the engine fills only the limits that Skynet does not have", () => {
  assert.equal(lacksLimits(report), true);
  const [claude, codex] = withEngineLimits(report, limits, id).clis;
  assert.equal(claude!.quota.windows[0]!.used_percent, 40);
  const filled = {
    status: "ok",
    windows: [{ window: "5h", used_percent: 12, resets_at: "2026-12-14T15:00:00Z" }],
    models: [{ name: "Spark", used_percent: 7, resets_at: null }],
  };
  assert.deepEqual(codex!.quota, filled);
  assert.deepEqual(codex!.accounts!.map((each) => each.quota), [filled, { status: "loading", windows: [] }]);
});

void test("without engine limits the report stays the same", () => {
  assert.deepEqual(withEngineLimits(report, [], id), report);
});

const known = (account: string, extra: Partial<EngineUsageAccount> = {}): EngineUsageAccount => ({
  account,
  access: "allowed",
  resetCredits: 0,
  creditExpiresAt: null,
  resetOptions: [],
  ...extra,
});
const option = (creditId: string, label: string) => ({ creditId, label, count: 1, expiresAt: null });
const withClaude = (credits: unknown): CliUsageReport =>
  ({ ...report, clis: report.clis.map((entry) => (entry.cli === "claude" ? { ...entry, quota: { ...entry.quota, credits } } : entry)) }) as CliUsageReport;

void test("a reset that the engine knows is marked, and Skynet's own count stays", () => {
  const codex = withEngineLimits(report, limits, id, [known("codex-cli", { resetCredits: 2 })]).clis[1]!;
  assert.deepEqual(codex.quota.credits, { resets_available: 2, resets_expire_at: null, engine: true });
  const claude = [known("claude-code", { resetCredits: 1, resetOptions: [option("a", "Weekly reset")] })];
  const read = (credits: unknown) => withEngineLimits(withClaude(credits), [], id, claude).clis[0]!.quota.credits;
  const weekly = { id: "a", kind: "weekly", count: 1, expires_at: null };
  assert.deepEqual(read(null), { resets_available: 1, resets_expire_at: null, engine: true, options: [weekly] });
  const none = { resets_available: 0, resets_expire_at: null, options: [] };
  assert.deepEqual(read(none), none);
  const other = { resets_available: 1, resets_expire_at: null, options: [{ ...weekly, id: "b" }] };
  assert.deepEqual(read(other), other);
});

void test("a kind of Claude reset with no name here stays with Skynet's own reader", () => {
  const accounts = [known("claude-code", { resetCredits: 1, resetOptions: [option("a", "New reset")] })];
  assert.equal(withEngineLimits(report, [], id, accounts).clis[0]!.quota.credits, undefined);
});

void test("an account that waits for the user's permission asks for it, unless its numbers are known", () => {
  const ask = [known("codex-cli", { access: "ask" }), known("claude-code", { access: "ask" })];
  const [claude, codex] = withEngineLimits(report, [], id, ask).clis;
  assert.equal(claude!.quota.status, "ok");
  assert.deepEqual(codex!.quota, { status: "needs_access", windows: [], engine_access: true });
  assert.equal(codex!.accounts![1]!.quota.status, "loading");
  const denied = withEngineLimits(report, [], id, [known("codex-cli", { access: "denied" })]);
  assert.equal(denied.clis[1]!.quota.status, "unavailable");
});
