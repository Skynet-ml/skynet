import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { eventually, startFakeAccounts, type FakeAccounts } from "../fake/providers-setup.ts";
import type { Context } from "../src/context.ts";
import { createUsage } from "../src/usage.ts";
import { adapterDir } from "./harness.ts";

let fake: FakeAccounts;
before(async () => void (fake = await startFakeAccounts()));
after(() => fake?.stop());

test("limits come from the account's own CLI", async () => {
  const homePath = fake.folder("a", { email: "a@example.invalid", used: 42, credits: 1 });
  await fake.chat.providers.save({ account: "codex_a", driver: "codex", enabled: true, config: { binaryPath: fake.cli, homePath } });
  const limits = await eventually(async () => {
    const found = (await fake.chat.usage.limits()).filter((limit) => limit.account === "codex_a");
    return found.length > 0 ? found : undefined;
  }, "limits");
  assert.deepEqual(limits.map((limit) => limit.usedPercent), [42, 5]);
  assert.deepEqual(limits.map(({ kind, modelIds }) => [kind, modelIds]), [["session", null], ["weekly", null]]);
  assert.ok(limits.every((limit) => limit.label !== "" && Date.parse(limit.resetsAt!) === 4_000_000_000_000));
});

test("a reset of the fake account ends its limit, and the next one finds no credit", async () => {
  const account = async () => (await fake.chat.usage.accounts()).find((entry) => entry.account === "codex_a");
  assert.deepEqual(await account(), { account: "codex_a", access: "allowed", unavailable: null, resetCredits: 1, nextCreditId: null, creditExpiresAt: null, resetOptions: [] });
  assert.deepEqual(await fake.chat.usage.redeemReset("codex_a"), { outcome: "reset", warning: null });
  await eventually(async () => ((await account())?.resetCredits === 0 ? true : undefined), "used credit");
  assert.equal((await fake.chat.usage.limits()).find((limit) => limit.account === "codex_a")?.usedPercent, 0);
  assert.equal((await fake.chat.usage.redeemReset("codex_a")).outcome, "noCredit");
  await assert.rejects(fake.chat.usage.redeemReset("nobody"), { code: "refused" });
});

test("accounts say when the CLI needs the user's permission, and when the user refused it", async () => {
  const provider = (instanceId: string, more: object) => ({ instanceId, usageLimits: { checkedAt: "", windows: [], ...more } });
  const providers = [provider("ask", { needsUsageAccess: true }), provider("no", { needsUsageAccess: true, usageAccessDenied: true }), { instanceId: "none" }];
  const usage = createUsage({ connection: { call: async () => ({ providers }) } } as unknown as Context);
  assert.deepEqual((await usage.accounts()).map(({ account, access }) => [account, access]), [["ask", "ask"], ["no", "denied"]]);
});

test("a CLI with kinds of resets gives each one, and the picked one reaches T3", async () => {
  const calls: unknown[] = [];
  const options = [{ creditId: "g1", label: "Weekly reset", description: "d", availableCount: 2, expiresAt: "2027-01-01T00:00:00Z" }];
  const providers = [{ instanceId: "claudeAgent", usageLimits: { checkedAt: "", windows: [], resetCredits: { availableCount: 2, options } } }];
  const call = async (method: string, input: unknown) => (method === "server.getConfig" ? { providers } : (calls.push(input), { outcome: "reset" }));
  const usage = createUsage({ connection: { call } } as unknown as Context);
  assert.deepEqual((await usage.accounts())[0]!.resetOptions, [{ creditId: "g1", label: "Weekly reset", count: 2, expiresAt: "2027-01-01T00:00:00Z" }]);
  assert.deepEqual(await usage.redeemReset("claudeAgent", "g1"), { outcome: "reset", warning: null });
  assert.deepEqual(calls, [{ instanceId: "claudeAgent", creditId: "g1" }]);
});

test("context is empty before the first turn, then it is what the CLI reports", async () => {
  await fake.chat.providers.save({
    account: "acp_usage", driver: "acpRegistry", enabled: true,
    environment: [{ name: "FAKE_ACP_NO_LOGIN", value: "1", secret: false }, { name: "FAKE_ACP_STATE", value: join(fake.baseDir, "usage-state"), secret: false }],
    config: { source: "local", commandPath: process.execPath, commandArgs: [join(adapterDir, "fake/providers-acp-agent.ts")] },
  });
  await eventually(async () => ((await fake.chat.providers.list()).find((entry) => entry.account === "acp_usage")?.status === "ready" ? true : undefined), "ready agent");
  const chatId = randomUUID();
  await fake.chat.threads.create({ id: chatId, folder: fake.project, title: "t", model: { account: "acp_usage", model: "default" }, permissionMode: "approval-required" });
  assert.deepEqual(await fake.chat.usage.context(chatId), { usedTokens: null, contextWindow: null });
  await fake.chat.turns.send(chatId, { messageId: randomUUID(), text: "hi" });
  const context = await eventually(async () => {
    const now = await fake.chat.usage.context(chatId);
    return now.usedTokens === null ? undefined : now;
  }, "context");
  assert.deepEqual(context, { usedTokens: 1200, contextWindow: 8000 });
});
