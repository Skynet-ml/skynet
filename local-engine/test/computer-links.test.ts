/** Two fake engines on this computer connect by a code. One moves a chat to the other and reads it there. */
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";
import { setTimeout as sleep } from "node:timers/promises";
import { openLocalChat, startSidecar, type HandoffState, type LocalChat, type LocalChatError, type MovedChatState, type PhoneAccessState, type Sidecar } from "../src/index.ts";
import { FAKE_ACCOUNT, letMove, makeBaseDir, sidecarOptions, watch } from "./harness.ts";

const model = { account: FAKE_ACCOUNT, model: "default" };

async function until<T>(find: () => T | undefined | false | null | Promise<T | undefined | false | null>, what: string, tries = 600): Promise<T> {
  for (; tries > 0; tries--) {
    const value = await find();
    if (value) return value;
    await sleep(100);
  }
  assert.fail(`No ${what}.`);
}

function repository(base: string): string {
  const folder = join(base, "app");
  mkdirSync(folder);
  const git = (...args: string[]) =>
    execFileSync("git", ["-c", "user.name=t", "-c", "user.email=t@example.invalid", ...args], { cwd: folder, env: { ...process.env, GIT_AUTHOR_DATE: "2026-01-01T00:00:00Z", GIT_COMMITTER_DATE: "2026-01-01T00:00:00Z" } });
  git("init", "-q", "-b", "main");
  writeFileSync(join(folder, "a.txt"), "one\n");
  git("add", ".");
  git("commit", "-qm", "first");
  git("remote", "add", "origin", "https://example.invalid/acme/app.git");
  return folder;
}

test("a code connects two computers, a chat moves over the link and stays readable, and the end of the link ends it", { timeout: 240_000 }, async () => {
  const sidecars: Sidecar[] = [];
  const chats: LocalChat[] = [];
  try {
    const [hereBase, thereBase] = [makeBaseDir(), makeBaseDir()];
    for (const base of [hereBase, thereBase]) {
      const sidecar = await startSidecar(sidecarOptions(base));
      sidecars.push(sidecar);
      chats.push(await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken }));
    }
    const [here, there] = chats as [LocalChat, LocalChat];
    const address = sidecars[1]!.httpBaseUrl;
    const access: PhoneAccessState[] = [];
    there.phoneAccess.watch((state) => access.push(state), assert.ifError);

    await assert.rejects(there.computerLinks.invite({ address: "javascript:alert(1)", access: "auto" }), { code: "invalid" });
    await assert.rejects(here.computerLinks.connect("hello"), { code: "invalid", reason: "not_a_code" });

    const cancelled = await there.computerLinks.invite({ address, access: "auto" });
    assert.deepEqual((await until(() => access.at(-1), "first state")).links, [], "a code is no phone link");
    await there.phoneAccess.cancelLink(cancelled.id);
    await assert.rejects(here.computerLinks.connect(cancelled.code), { code: "refused", reason: "code_refused" });

    const { code } = await there.computerLinks.invite({ address, access: "auto-accept-edits" });
    assert.ok(!code.includes("http"), "the code is no address that a browser opens");
    const { environmentId, name } = await here.computerLinks.connect(` ${code}\n`);
    const machine = await there.computerLinks.here();
    assert.deepEqual([machine.name, machine.ownName, machine.kind], [name, false, machine.foundKind]);
    const other = machine.foundKind === "server" ? "laptop" : "server";
    assert.equal((await there.computerLinks.changeHere({ name: "  Studio " })).name, "Studio");
    assert.deepEqual(await there.computerLinks.changeHere({ kind: other }), { name: "Studio", ownName: true, kind: other, foundKind: machine.foundKind, previewTunnel: true });
    await assert.rejects(there.computerLinks.changeHere({ name: "a".repeat(65) }), { code: "invalid" });
    await there.computerLinks.changeHere({ kind: machine.foundKind });
    assert.deepEqual(await there.computerLinks.changeHere({ name: " " }), machine, "an empty name brings the machine's own name back");
    assert.deepEqual(await here.computerLinks.looks(), {}, "a link without full access does not read the settings there");
    await assert.rejects(here.computerLinks.connect(code), { code: "refused" }, "a code works once");
    const [link] = await here.computerLinks.list();
    assert.deepEqual([link!.environmentId, link!.name, link!.access, link!.status], [environmentId, name, "auto-accept-edits", "online"]);
    assert.deepEqual(await there.computerLinks.list(), [], "a link works one way");
    const guest = await until(() => access.at(-1)?.computers[0], "the computer in the list");
    assert.ok(guest.label && !guest.label.includes("T3"));
    assert.deepEqual([access.at(-1)!.devices, access.at(-1)!.apps], [[], []]);
    await there.phoneAccess.revokeAllDevices();
    assert.equal(access.at(-1)!.computers.length, 1, "phones and computers are apart");

    await there.threads.create({ id: "there", folder: repository(thereBase), title: "there", model, permissionMode: "auto-accept-edits" });
    await here.threads.create({ id: "moves", folder: repository(hereBase), title: "The chat", model, permissionMode: "auto-accept-edits" });
    const view = watch(here, "moves");
    await here.turns.send("moves", { messageId: crypto.randomUUID(), text: "[[say:hello from here]]" });
    await view.frame("turn_end");
    view.stop();
    const early: LocalChatError[] = [];
    here.movedChat.watch("moves", () => assert.fail("the chat is here"), (error) => early.push(error));
    assert.equal((await until(() => early[0], "error")).code, "not_found");

    const moves: Array<HandoffState | null> = [];
    here.handoff.watch("moves", (state) => moves.push(state), assert.ifError);
    await here.handoff.start("moves", environmentId);
    await letMove(here, "moves");
    await until(() => moves.at(-1)?.phase === "moved" || (moves.at(-1)?.phase === "failed" && assert.fail(JSON.stringify(moves))), "move");

    const moved: MovedChatState[] = [];
    const errors: LocalChatError[] = [];
    here.movedChat.watch("moves", (state) => moved.push(state), (error) => errors.push(error));
    const text = () => JSON.stringify(moved.at(-1)?.messages ?? "");
    await until(() => text().includes("hello from here"), "the old answer");
    assert.equal(moved.at(-1)!.title, "The chat");
    assert.equal(moved.at(-1)!.computer, name);

    const arrived = await until(async () => (await there.threads.list()).find(({ title }) => title === "The chat"), "the chat there");
    assert.equal(await here.handoff.limit("moves"), null);
    assert.equal(await there.handoff.limit(arrived.id), "auto-accept-edits");
    await there.handoff.adopt(arrived.id);
    await until(async () => (await there.handoff.limit(arrived.id)) === null, "no limit");

    await there.turns.send(arrived.id, { messageId: crypto.randomUUID(), text: "[[say:answered there]]" });
    await until(() => text().includes("answered there") && moved.at(-1)!.working === false, "the new answer");
    await here.movedChat.loadEarlier("moves");

    assert.deepEqual(await here.computerLinks.disconnect(environmentId), { endedThere: true, unfinishedImport: false });
    assert.deepEqual(await here.computerLinks.list(), []);
    await until(() => access.at(-1)?.computers.length === 0, "the computer to go from the list");
    const after: LocalChatError[] = [];
    here.movedChat.watch("moves", () => {}, (error) => after.push(error));
    assert.equal((await until(() => after[0], "the end of the link")).reason, "not_linked");
    await assert.rejects(here.computerLinks.disconnect(environmentId), { code: "not_found" });
  } finally {
    for (const chat of chats) await chat.close();
    for (const sidecar of sidecars) await sidecar.stop();
  }
});

test("a computer with a full link makes the code that links a third one, and a lower link does not", { timeout: 240_000 }, async () => {
  const sidecars: Sidecar[] = [];
  const chats: LocalChat[] = [];
  try {
    for (const base of [makeBaseDir(), makeBaseDir(), makeBaseDir()]) {
      const sidecar = await startSidecar(sidecarOptions(base));
      sidecars.push(sidecar);
      chats.push(await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken }));
    }
    const [here, studio, laptop] = chats as [LocalChat, LocalChat, LocalChat];
    const address = sidecars[1]!.httpBaseUrl;
    await studio.computerLinks.changeHere({ name: "Studio" });

    const low = await here.computerLinks.connect((await studio.computerLinks.invite({ address, access: "auto" })).code);
    await assert.rejects(here.computerLinks.inviteTo(low.environmentId, "auto"), { code: "refused", reason: "disabled" });
    await here.computerLinks.disconnect(low.environmentId);
    await assert.rejects(here.computerLinks.inviteTo(low.environmentId, "auto"), { code: "refused", reason: "unknown" });

    const { environmentId } = await here.computerLinks.connect((await studio.computerLinks.invite({ address, access: "full-access" })).code);
    const made = await here.computerLinks.inviteTo(environmentId, "approval-required");
    assert.equal(made.name, "Studio");
    assert.ok(Date.parse(made.expiresAt) > Date.now());
    assert.deepEqual(await laptop.computerLinks.connect(made.code), { environmentId, name: "Studio" });
    assert.deepEqual((await laptop.computerLinks.list()).map(({ name, access, status }) => [name, access, status]), [["Studio", "approval-required", "online"]]);
    await assert.rejects(laptop.computerLinks.connect(made.code), { code: "refused" }, "a code works once");
  } finally {
    for (const chat of chats) await chat.close();
    for (const sidecar of sidecars) await sidecar.stop();
  }
});
