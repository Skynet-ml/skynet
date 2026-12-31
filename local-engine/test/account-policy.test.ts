import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { eventually, startFakeAccounts, type FakeAccounts } from "../fake/providers-setup.ts";
import { pickAccount, withAccountPolicy } from "../src/account-policy.ts";
import { T3Connection } from "../src/connection.ts";
import type { Context } from "../src/context.ts";
import { createMcp } from "../src/mcp.ts";
import { createProviders, toAccount } from "../src/providers.ts";
import { Shell } from "../src/shell.ts";
import { createStream } from "../src/stream.ts";
import { WS_METHODS, type ServerProvider } from "../src/t3.ts";
import { createThreads } from "../src/threads.ts";
import { createTurns } from "../src/turns.ts";
import type { LocalChat } from "../src/types.ts";
import { createUsage } from "../src/usage.ts";
import { watch } from "./harness.ts";

const NOW = Date.parse("2026-01-01T00:00:00Z");
const provider = (instanceId: string, usedPercent: number, more: object = {}) =>
  ({
    instanceId, driver: "codex", enabled: true, installed: true, auth: { status: "authenticated" }, models: [{ slug: "m" }],
    usageLimits: { checkedAt: "2026-01-01T00:00:00Z", windows: [{ id: "session", kind: "session", label: "Session", usedPercent, resetsAt: "2026-01-01T03:00:00Z" }] },
    ...more,
  }) as unknown as ServerProvider;

test("pickAccount moves only from a full account to one of the same CLI that can take the chat", () => {
  const pick = (...providers: ServerProvider[]) => pickAccount(providers, "a", "m", NOW);
  assert.equal(pick(provider("a", 99), provider("b", 0)), null);
  assert.equal(pick(provider("a", 100), provider("b", 100), provider("c", 10)), "c");
  assert.equal(pick(provider("a", 100)), null);
  for (const more of [{ driver: "claudeAgent" }, { enabled: false }, { installed: false }, { availability: "unavailable" }, { auth: { status: "unauthenticated" } }, { models: [{ slug: "other" }] }]) {
    assert.equal(pick(provider("a", 100), provider("b", 0, more)), null, JSON.stringify(more));
  }
  assert.equal(pick(provider("a", 100, { usageLimits: undefined }), provider("b", 0)), null);
  // The window reset after the last reading.
  assert.equal(pickAccount([provider("a", 100), provider("b", 0)], "a", "m", NOW + 4 * 3_600_000), null);
});

test("an account tells its color, its mark and a version that does not work", () => {
  const told = (more: object) => {
    const { color, mark, incompatible } = toAccount(provider("a", 0, { status: "ready", ...more }));
    return [color, mark, incompatible];
  };
  const advisory = (status: string) => ({ compatibilityAdvisory: { status, message: "m", recommendedVersion: null, recommendedRange: ">=2.0.0" } });
  assert.deepEqual(told({}), [null, null, null]);
  assert.deepEqual(told({ accentColor: "#1a2b3c", badgeLabel: "Early Access" }), ["#1a2b3c", "Early Access", null]);
  assert.deepEqual(told({ accentColor: "url(x)" }), [null, null, null]);
  assert.deepEqual(told(advisory("broken"))[2], { status: "broken", recommended: ">=2.0.0" });
  assert.deepEqual(told(advisory("unsupported"))[2], { status: "unsupported", recommended: ">=2.0.0" });
  assert.equal(told(advisory("graceful"))[2], null);
  assert.equal(told({ ...advisory("unsupported"), status: "warning" })[2], null);
  assert.equal(told({ ...advisory("broken"), status: "error", auth: { status: "unauthenticated" } })[2], null);
});

test("pickAccount follows the user's order, and then T3's", () => {
  const providers = ["a", "b", "c", "d"].map((account) => provider(account, account === "a" ? 100 : 0));
  assert.equal(pickAccount(providers, "a", "m", NOW, ["a", "d", "c"]), "d");
  assert.equal(pickAccount(providers, "a", "m", NOW, ["a"]), "b");
  const full = providers.map((entry) => (entry.instanceId === "d" ? provider("d", 100) : entry));
  assert.equal(pickAccount(full, "a", "m", NOW, ["d", "c", "b"]), "c");
});

let fake: FakeAccounts;
let context: Context;
// T3 keeps one connection for each token, so these tests use one context and not `fake.chat`.
let chat: Pick<LocalChat, "threads" | "stream" | "providers">;
before(async () => {
  fake = await startFakeAccounts();
  for (const [name, used] of [["full", 100], ["room", 10]] as const) {
    await fake.chat.providers.save({
      account: `codex_${name}`, driver: "codex", enabled: true,
      config: { binaryPath: fake.cli, homePath: fake.folder(name, { email: `${name}@example.invalid`, used }) },
    });
  }
  await eventually(async () => {
    const accounts = new Set((await fake.chat.usage.limits()).map((limit) => limit.account));
    return accounts.has("codex_full") && accounts.has("codex_room") ? true : undefined;
  }, "limits of both accounts");
  const connection = await T3Connection.connect({ httpBaseUrl: fake.sidecar.httpBaseUrl, credential: fake.sidecar.bootstrapToken });
  context = { connection, shell: new Shell(connection) };
  await context.shell.ready();
  chat = { threads: createThreads(context, createMcp(context)), stream: createStream(context), providers: createProviders(context) };
});
after(async () => {
  context?.shell.close();
  await context?.connection.close();
  await fake?.stop();
});

/** Sends one message from the full account; returns the account of the chat and the error it shows. */
async function send(input: { switchAccountAtLimit?: boolean }) {
  const chatId = randomUUID();
  await chat.threads.create({ id: chatId, folder: fake.project, title: "t", model: { account: "codex_full", model: "fake-model" }, permissionMode: "approval-required" });
  await eventually(() => {
    try {
      return context.shell.thread(chatId);
    } catch {
      return undefined;
    }
  }, "chat");
  await withAccountPolicy(context, createTurns(context)).send(chatId, { messageId: randomUUID(), text: "hi", ...input });
  const watched = watch(chat as LocalChat, chatId);
  const error = await eventually(() => /usage limit \((.*?)\)/.exec(JSON.stringify(watched.updates))?.[1], "usage limit error in the chat");
  watched.stop();
  return { account: context.shell.thread(chatId).modelSelection.instanceId as string, error };
}

test("usage access is stored beside the account, whose folder stays", async () => {
  const stored = async () => (await context.connection.call(WS_METHODS.serverGetSettings, {})).providerInstances["codex_full" as never] as { usageAccess?: string; config: unknown };
  const before = await stored();
  for (const access of ["denied", "allowed"] as const) {
    await chat.providers.setUsageAccess("codex_full", access);
    assert.deepEqual(await stored(), { ...before, usageAccess: access });
  }
  await assert.rejects(chat.providers.setUsageAccess("nobody", "allowed"), { code: "not_found" });
  await eventually(async () => ((await createUsage(context).limits()).some((limit) => limit.account === "codex_full") ? true : undefined), "limits again");
});

test("the color of an account is stored beside it, and can go", async () => {
  const stored = async () => (await context.connection.call(WS_METHODS.serverGetSettings, {})).providerInstances["codex_full" as never] as { accentColor?: string };
  const shown = (color: string | null) =>
    eventually(async () => ((await chat.providers.list()).find((entry) => entry.account === "codex_full")?.color === color ? true : undefined), `color ${color}`);
  const before = await stored();
  await chat.providers.setColor("codex_full", "#1a2b3c");
  await shown("#1a2b3c");
  assert.deepEqual(await stored(), { ...before, accentColor: "#1a2b3c" });
  await assert.rejects(chat.providers.setColor("codex_full", "red"), { code: "invalid" });
  await assert.rejects(chat.providers.setColor("nobody", "#1a2b3c"), { code: "not_found" });
  await chat.providers.setColor("codex_full");
  await shown(null);
  assert.deepEqual(await stored(), before);
});

test("a folder whose Claude settings turn auto mode off limits that mode only there", async () => {
  mkdirSync(join(fake.project, ".claude"), { recursive: true });
  writeFileSync(join(fake.project, ".claude", "settings.json"), JSON.stringify({ permissions: { disableAutoMode: "disable" } }));
  assert.deepEqual(await chat.providers.modeLimits("claudeAgent", fake.project), [{ mode: "auto", reason: "project-settings" }]);
  assert.deepEqual(await chat.providers.modeLimits("claudeAgent", fake.baseDir), []);
  assert.deepEqual(await chat.providers.modeLimits("codex_full", fake.project), []);
});

test("on by default: the turn runs on the account with room", async () => {
  assert.deepEqual(await send({}), { account: "codex_room", error: "room@example.invalid" });
});

test("off: the chat stays and shows the CLI's own error", async () => {
  assert.deepEqual(await send({ switchAccountAtLimit: false }), { account: "codex_full", error: "full@example.invalid" });
});

test("on, but no other account has room: the chat stays and shows the CLI's own error", async () => {
  await chat.providers.save({ account: "codex_room", driver: "codex", enabled: false });
  await eventually(async () => ((await chat.providers.list()).find((entry) => entry.account === "codex_room")?.enabled === false ? true : undefined), "disabled account");
  assert.deepEqual(await send({}), { account: "codex_full", error: "full@example.invalid" });
});
