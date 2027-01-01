/** Limits from the user's own address and from a CLIProxyAPI hub, on a real server with a fake source. */
import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { startUsageSource } from "../fake/usage-sources.ts";
import type { Context } from "../src/context.ts";
import { openLocalChat, type LocalChat } from "../src/index.ts";
import type { Sidecar } from "../src/sidecar.ts";
import { createUsageSources } from "../src/usage-sources.ts";
import { startTestSidecar } from "./harness.ts";

const KEY = "made-up-management-key";
let sidecar: Sidecar;
let chat: LocalChat;
let fake: Awaited<ReturnType<typeof startUsageSource>>;
before(async () => {
  fake = await startUsageSource(KEY);
  ({ sidecar } = await startTestSidecar());
  chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
});
after(async () => {
  await chat?.close();
  await sidecar?.stop();
  await fake?.stop();
});

test("an HTTP address gives its limits, and its token stays inside", async () => {
  assert.deepEqual(await chat.usageSources.list(), []);
  const [wrong] = await chat.usageSources.save({ kind: "http", url: `${fake.url}/quota`, key: "wrong" });
  assert.ok(wrong!.error, "a refused token is an error on the row");
  assert.deepEqual(wrong!.accounts, []);

  const saved = await chat.usageSources.save({ id: wrong!.id, name: "Team", kind: "http", url: `${fake.url}/quota`, key: KEY });
  assert.equal(saved.length, 1);
  const { checkedAt, accounts, ...source } = saved[0]!;
  assert.deepEqual(source, { id: wrong!.id, name: "Team", label: "Team", kind: "http", url: `${fake.url}/quota`, hasKey: true, enabled: true, error: null, unread: [] });
  assert.ok(Date.parse(checkedAt!) > 0);
  assert.equal(accounts[0]!.name, "Team pool");
  assert.deepEqual(accounts[0]!.limits.map(({ kind, label, usedPercent }) => [kind, label, usedPercent]), [["weekly", "Weekly", 33]]);
  assert.ok(!JSON.stringify(saved).includes(KEY));

  // An edit without a key keeps the saved one.
  const [renamed] = await chat.usageSources.save({ id: source.id, kind: "http", url: source.url });
  assert.equal(renamed!.error, null);
  assert.equal(renamed!.label, null);
});

test("the saved token does not go to a new address", async () => {
  const other = await startUsageSource("another-key");
  try {
    const [source] = await chat.usageSources.list();
    const [moved] = await chat.usageSources.save({ id: source!.id, kind: "http", url: `${other.url}/quota` });
    assert.equal(moved!.hasKey, false);
    assert.ok(moved!.error);
    assert.ok(other.refused() > 0);
  } finally {
    await other.stop();
  }
});

test("a hub gives the limits of its accounts, names what T3 cannot read, and uses one reset", async () => {
  await assert.rejects(chat.usageSources.save({ kind: "cliproxy", url: fake.url }), { code: "invalid" });
  const hubOf = (sources: Awaited<ReturnType<LocalChat["usageSources"]["list"]>>) => sources.find(({ kind }) => kind === "cliproxy")!;
  const hub = hubOf(await chat.usageSources.save({ kind: "cliproxy", url: fake.url, key: KEY }));
  assert.equal(hub.error, null);
  assert.deepEqual(hub.unread, ["unheard-of"]);
  const [account] = hub.accounts;
  assert.deepEqual([account!.name, account!.driver, account!.limits[0]!.usedPercent, account!.resetCredits, account!.nextCreditId], ["first@example.invalid", "codex", 78, 1, "first"]);
  await assert.rejects(chat.usageSources.save({ kind: "cliproxy", url: fake.url, key: KEY }), { code: "invalid" });

  assert.equal((await chat.usageSources.redeemReset(hub.id, account!.id, account!.nextCreditId!)).outcome, "reset");
  assert.equal(hubOf(await chat.usageSources.refresh()).accounts[0]!.limits[0]!.usedPercent, 0);
});

test("a source that is off gives no limits and is not read, and a removed one is gone", async () => {
  const hub = (await chat.usageSources.list()).find(({ kind }) => kind === "cliproxy")!;
  const off = (await chat.usageSources.setEnabled(hub.id, false)).find(({ id }) => id === hub.id)!;
  assert.deepEqual([off.enabled, off.accounts, off.hasKey], [false, [], true]);
  const reads = fake.paths.length;
  await chat.usageSources.refresh();
  assert.equal(fake.paths.length, reads);
  const on = (await chat.usageSources.setEnabled(hub.id, true)).find(({ id }) => id === hub.id)!;
  assert.equal(on.accounts.length, 1);
  assert.ok((await chat.usageSources.remove(hub.id)).every(({ id }) => id !== hub.id));
  await assert.rejects(chat.usageSources.remove(hub.id), { code: "not_found" });
  await assert.rejects(chat.usageSources.setEnabled("constructor", true), { code: "not_found" });
});

test("a wrong address or kind changes nothing", async () => {
  const before = (await chat.usageSources.list()).map(({ id }) => id);
  for (const input of [{ kind: "http", url: "file:///etc" }, { kind: "http", url: "https://me:pass@example.invalid" }, { kind: "ftp", url: "https://example.invalid" }, { kind: "http", url: "" }]) {
    await assert.rejects(chat.usageSources.save(input as never), { code: "invalid" });
  }
  assert.deepEqual((await chat.usageSources.list()).map(({ id }) => id), before);
});

test("a T3 that sends no reading fails, and does not look empty", async () => {
  const connection = { subscribe: () => () => {}, call: async () => ({ usageLimitSources: {} }) };
  await assert.rejects(createUsageSources({ connection } as unknown as Context, 20).list(), { code: "disconnected" });
});
