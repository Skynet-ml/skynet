/** Two or three fake engines on this computer: named codes, the chats of a linked computer, answers and new chats there. */
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { once } from "node:events";
import { mkdirSync, readdirSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { join } from "node:path";
import { test } from "node:test";
import { inspect } from "node:util";
import { setImmediate, setTimeout as sleep } from "node:timers/promises";
import { createComputerLinks, leastLoaded } from "../src/computer-links.ts";
import { openLocalChat, startSidecar, type LocalChat, LocalChatError, type MovedChatState, type PhoneAccessState, type Sidecar } from "../src/index.ts";
import { T3Connection } from "../src/connection.ts";
import type { Context } from "../src/context.ts";
import { WS_METHODS } from "../src/t3.ts";
import { linkedChatId, linkedEngines } from "../src/linked-engine.ts";
import { adapterDir, FAKE_ACCOUNT, makeBaseDir, sidecarOptions } from "./harness.ts";

const model = { account: FAKE_ACCOUNT, model: "default" };
const linksOf = (chat: LocalChat) => chat.computerLinks;
const movedOf = (chat: LocalChat) => chat.movedChat;

async function until<T>(find: () => T | undefined | false | null | Promise<T | undefined | false | null>, what: string, tries = 300): Promise<T> {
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
  const git = (...args: string[]) => execFileSync("git", ["-c", "user.name=t", "-c", "user.email=t@example.invalid", ...args], { cwd: folder });
  git("init", "-q", "-b", "main");
  writeFileSync(join(folder, "a.txt"), "one\n");
  git("add", ".");
  git("commit", "-qm", "first");
  git("remote", "add", "origin", "https://example.invalid/acme/app.git");
  return folder;
}

/** T3 refuses a busy computer. The load of the machine that runs the test must not decide. */
function idleOptions(baseDir: string): ReturnType<typeof sidecarOptions> {
  const options = sidecarOptions(baseDir);
  return { ...options, env: { ...options.env, NODE_OPTIONS: `--require ${join(adapterDir, "fake/idle-computer.cjs")}` } };
}

async function engines(count: number, work: (chats: LocalChat[], sidecars: Sidecar[], bases: string[]) => Promise<void>, settings: (options: ReturnType<typeof sidecarOptions>) => object = () => ({})): Promise<void> {
  const sidecars: Sidecar[] = [];
  const chats: LocalChat[] = [];
  const bases: string[] = [];
  try {
    for (let index = 0; index < count; index++) {
      bases.push(makeBaseDir());
      const options = idleOptions(bases[index]!);
      const sidecar = await startSidecar({ ...options, ...settings(options) });
      sidecars.push(sidecar);
      chats.push(await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken }));
    }
    await work(chats, sidecars, bases);
  } finally {
    for (const chat of chats) await chat.close();
    for (const sidecar of sidecars) await sidecar.stop();
  }
}

const read = (code: string) => JSON.parse(Buffer.from(code.slice("skynet-link:".length), "base64url").toString()) as Record<string, string>;
const write = (value: object) => `skynet-link:${Buffer.from(JSON.stringify(value)).toString("base64url")}`;

test("the code names its computer, and no other computer gets the pairing code", { timeout: 240_000 }, () =>
  engines(3, async (chats, sidecars) => {
    const [here, there, other] = chats as [LocalChat, LocalChat, LocalChat];
    const made = await linksOf(there).invite({ address: sidecars[1]!.httpBaseUrl, access: "read-only" });
    const inside = read(made.code);
    assert.ok(made.name);
    assert.equal(inside.name, made.name);
    // The address answers now as another computer.
    await assert.rejects(here.computerLinks.connect(write({ ...inside, address: sidecars[2]!.httpBaseUrl })), (error: LocalChatError) => {
      assert.equal(error.code, "refused");
      assert.ok(inside.secret && !inspect(error, { depth: 10 }).includes(inside.secret), "no pairing code in the error");
      return true;
    });
    assert.deepEqual(await here.computerLinks.list(), []);
    const link = await here.computerLinks.connect(made.code);
    assert.deepEqual([link.environmentId, link.name], [inside.environmentId, made.name]);
    // A code of an older app names nobody.
    const old = read((await linksOf(other).invite({ address: sidecars[2]!.httpBaseUrl, access: "read-only" })).code);
    await here.computerLinks.connect(write({ address: old.address, access: old.access, secret: old.secret }));
    assert.equal((await here.computerLinks.list()).length, 2);
  }));

test("a full-access link lists the chats, answers in them and starts a new one until the link ends", { timeout: 240_000 }, () =>
  engines(3, async (chats, sidecars, bases) => {
    const [here, there, low] = chats as [LocalChat, LocalChat, LocalChat];
    const logged: string[] = [];
    const original = { log: console.log, warn: console.warn, error: console.error };
    for (const key of ["log", "warn", "error"] as const) console[key] = (...args: unknown[]) => (logged.push(args.map(String).join(" ")), original[key](...args));
    try {
      const folder = repository(bases[1]!);
      await there.threads.create({ id: "one", folder, title: "First there", model, permissionMode: "auto" });
      await there.threads.create({ id: "old", folder, title: "Archived there", model, permissionMode: "auto" });
      await there.threads.setArchived("old", true);
      const full = await linksOf(there).invite({ address: sidecars[1]!.httpBaseUrl, access: "full-access" });
      const { environmentId, name } = await here.computerLinks.connect(full.code);
      const lowCode = await linksOf(low).invite({ address: sidecars[2]!.httpBaseUrl, access: "auto" });
      const lowLink = await here.computerLinks.connect(lowCode.code);
      const links = linksOf(here);
      const moved = movedOf(here);

      const { kind } = await linksOf(there).changeHere({ kind: "cloud" });
      assert.deepEqual(await links.looks(), { [environmentId]: { name, kind } }, "only the link with full access tells its name and picture");

      await assert.rejects(links.chats(lowLink.environmentId), { reason: "needs_full_access" });
      await assert.rejects(links.chats("nobody"), { reason: "not_linked" });

      // At the same time, so both use one session.
      const [listed] = await Promise.all([links.chats(environmentId), links.chats(environmentId)]);
      assert.deepEqual(listed!.map(({ title }) => title), ["First there"]);
      const { id } = listed![0]!;

      const states: MovedChatState[] = [];
      const errors: LocalChatError[] = [];
      moved.watch(id, (state) => states.push(state), (error) => errors.push(error));
      await until(() => states.at(-1)?.canAnswer, "right to answer");
      assert.equal(states.at(-1)!.computer, name);
      await assert.rejects(moved.send(id, { messageId: "m0", text: "  " }), { code: "invalid" });
      await assert.rejects(moved.send("link:a", { messageId: "m0", text: "x" }), { code: "invalid" });
      const messageId = crypto.randomUUID();
      await moved.send(id, { messageId, text: "[[say:written from here]]" });
      await moved.send(id, { messageId, text: "[[say:written from here]]" });
      await until(() => JSON.stringify(states.at(-1)!.messages).includes("written from here") && !states.at(-1)!.working, "answer");
      assert.equal(states.at(-1)!.messages.filter(({ role }) => role === "user").length, 1, "a repeat is stored once");

      const choices = await moved.choices(id);
      assert.deepEqual([choices.clis, choices.accounts], [await there.models.listClis(), await there.providers.list()], "the lists of the other computer");
      const { permissionMode, interactionMode } = states.at(-1)!;
      assert.deepEqual([states.at(-1)!.model.account, permissionMode, interactionMode], [model.account, "auto", "default"]);
      const other = { ...model, model: choices.clis.find(({ account }) => account === model.account)!.models.at(-1)!.id };
      await moved.setModel(id, other);
      await moved.setPermissionMode(id, "full-access");
      await until(() => states.at(-1)!.permissionMode === "full-access" && states.at(-1)!.model.model === other.model, "new model and mode");
      const [changed] = await there.threads.list();
      assert.deepEqual([changed!.model.model, changed!.permissionMode], [other.model, "full-access"]);
      const canPlan = choices.clis.find(({ account }) => account === model.account)!.planMode !== false;
      if (canPlan) {
        await moved.setInteractionMode(id, "plan");
        await until(() => states.at(-1)!.interactionMode === "plan", "plan mode");
        await moved.setInteractionMode(id, "default");
      } else await assert.rejects(moved.setInteractionMode(id, "plan"), { code: "unsupported" });

      const options = await links.startOptions();
      assert.deepEqual(options.missing, []);
      const project = options.projects.find(({ computers }) => computers.includes(environmentId))!;
      const fake = options.models.find(({ key }) => key.includes(FAKE_ACCOUNT))!;
      assert.deepEqual([project.computers, fake.computers], [[environmentId], [environmentId, "here"]], "only full access counts, and this computer");
      const weights = { here: 0 };
      const chatId = crypto.randomUUID();
      await assert.rejects(links.start({ chatId, weights, project: "none", model: fake.key, text: "x", permissionMode: "auto" }), { reason: "no_computer" });
      await assert.rejects(links.start({ chatId, project: project.key, model: fake.key, text: "x", permissionMode: undefined as never }), { code: "invalid" });
      const input = { chatId, weights, project: project.key, model: fake.key, text: "[[say:new work]]\nmore", permissionMode: "approval-required" } as const;
      // The first answer is lost in each way: the page asks again while the first start runs, and after it.
      const [started, again] = await Promise.all([links.start(input), links.start(input)]);
      assert.deepEqual([again, await links.start(input)], [started, started]);
      assert.ok(started.id);
      assert.equal(started.name, name);
      const fresh: MovedChatState[] = [];
      moved.watch(started.id, (state) => fresh.push(state), (error) => errors.push(error));
      await until(() => JSON.stringify(fresh.at(-1)?.messages ?? "").includes("new work") && !fresh.at(-1)!.working, "answer of the new chat");
      assert.equal(fresh.at(-1)!.messages.filter(({ role }) => role === "user").length, 1, "a repeated start is one message");
      const [arrived, second] = (await there.threads.list()).filter(({ title }) => title === "[[say:new work]]");
      assert.equal(second, undefined, "a repeated start is one chat");
      assert.equal(arrived!.permissionMode, "approval-required");
      assert.deepEqual(errors, []);

      const access: PhoneAccessState[] = [];
      there.phoneAccess.watch((state) => access.push(state), assert.ifError);
      const entries = await until(() => access.at(-1), "access");
      assert.equal(entries.devices.length, 1, "one session, however often it is used");

      await here.computerLinks.disconnect(environmentId);
      await assert.rejects(links.chats(environmentId), { reason: "not_linked" });
      await assert.rejects(moved.send(id, { messageId: crypto.randomUUID(), text: "late" }), { reason: "not_linked" });
      await until(() => access.at(-1)!.devices.every(({ connected }) => !connected), "the end of the session");
      const secret = read(full.code).secret!;
      assert.ok(!logged.join("\n").includes(secret), "no code in the log");
    } finally {
      Object.assign(console, original);
    }
  }));

test("a request of a chat on the linked computer is answered here, with files, and its work is stopped here", { timeout: 240_000 }, () =>
  engines(3, async (chats, sidecars, bases) => {
    const [here, there, low] = chats as [LocalChat, LocalChat, LocalChat];
    await there.threads.create({ id: "one", folder: repository(bases[1]!), title: "First there", model: { ...model, account: "turns" }, permissionMode: "approval-required" });
    await low.threads.create({ id: "low", folder: repository(bases[2]!), title: "Low", model, permissionMode: "auto" });
    const { environmentId } = await here.computerLinks.connect((await linksOf(there).invite({ address: sidecars[1]!.httpBaseUrl, access: "full-access" })).code);
    const lowLink = await here.computerLinks.connect((await linksOf(low).invite({ address: sidecars[2]!.httpBaseUrl, access: "auto" })).code);
    const moved = movedOf(here);
    const id = (await linksOf(here).chats(environmentId))[0]!.id;
    const states: MovedChatState[] = [];
    const errors: LocalChatError[] = [];
    moved.watch(id, (state) => states.push(state), (error) => errors.push(error));
    const frames = () => (states.at(-1)?.messages ?? []).flatMap((message) => ("frames" in message ? message.frames : []));
    const frame = (event: string) => frames().findLast((one) => one.event === event)?.data as Record<string, any> | undefined;
    const shows = (text: string) => until(() => JSON.stringify(states.at(-1)?.messages ?? "").includes(text) && !states.at(-1)!.working, text);

    await moved.send(id, { messageId: "m1", text: "[[tool:shell]]" });
    const approval = await until(() => frame("pending_approval"), "permission request");
    await assert.rejects(moved.answerApproval(id, { requestId: approval.id, decision: "yes" as never }), { code: "invalid" });
    await assert.rejects(moved.answerApproval(id, { requestId: "other", decision: "accept" }), { code: "not_found" });
    await moved.answerApproval(id, { requestId: approval.id, decision: "accept" });
    await shows("shell=yes");
    await assert.rejects(moved.answerApproval(id, { requestId: approval.id, decision: "accept" }), { code: "not_found" });

    await moved.send(id, { messageId: "m2", text: "[[ask]]" });
    const form = await until(() => frame("user_input_request"), "question");
    const [color, fruits, why] = form.questions as Array<{ id: string }>;
    const file = { name: "note.txt", mimeType: "text/plain", data: new TextEncoder().encode("from here") };
    await assert.rejects(moved.answerQuestion(id, { requestId: form.request_id, answers: { nothing: "x" } }), { code: "invalid" });
    await moved.answerQuestion(id, { requestId: form.request_id, answers: { [color!.id]: "red", [fruits!.id]: ["apple"], [why!.id]: "because" }, attachments: { [why!.id]: [file] } });
    await shows("because");
    await moved.send(id, { messageId: "m3", text: "[[ask]]" });
    const second = await until(() => frames().findLast((one) => one.event === "user_input_request" && (one.data as any).request_id !== form.request_id)?.data as Record<string, any> | undefined, "second question");
    await moved.dismissQuestion(id, second.request_id);
    await shows('cancel');

    // A file that was stored before the answer: on the other computer, and on the computer of the chat itself.
    const small = { uploadId: "a1", name: "stored.txt", mimeType: "text/plain", sizeBytes: 3, offset: 0, data: new TextEncoder().encode("abc") };
    await moved.send(id, { messageId: "m3b", text: "[[ask]]" });
    const seen = [form.request_id, second.request_id];
    const third = await until(() => frames().findLast((one) => one.event === "user_input_request" && !seen.includes((one.data as any).request_id))?.data as Record<string, any> | undefined, "third question");
    const own = await moved.addFile(id, small);
    await moved.answerQuestion(id, { requestId: third.request_id, answers: { [color!.id]: "red", [fruits!.id]: ["apple"] }, attachments: { [why!.id]: [file] }, uploads: { [why!.id]: [own!] } });
    await shows("stored.txt");
    const atHome = await movedOf(there).addFile("one", small);
    assert.deepEqual({ ...atHome, id: "" }, { type: "file", id: "", name: "stored.txt", mimeType: "text/plain", sizeBytes: 3 });
    await assert.rejects(movedOf(there).addFile("nothing", small), { code: "not_found" });

    // The repeat of a message with a file, as after a lost answer.
    for (let time = 0; time < 2; time++) await moved.send(id, { messageId: "m4", text: "", attachments: [file] });
    const filesOf = async (messageId: string) => (await there.media.attachments("one")).filter((one) => one.messageId === messageId).map(({ name }) => name);
    await until(async () => (await filesOf("m4")).length > 0, "file");
    assert.deepEqual(await filesOf("m4"), ["note.txt"]);
    const shown = (messageId: string) => states.at(-1)!.messages.filter((message) => message.id === messageId).length;
    await until(() => shown("m4") > 0 && !states.at(-1)!.working, "end of the turn");
    assert.equal(shown("m4"), 1);

    await moved.send(id, { messageId: "m5", text: "[[sleep:60000]]" });
    await until(() => states.at(-1)!.working, "work");
    await moved.stop(id);
    await until(() => !states.at(-1)!.working, "stop");
    await moved.send(id, { messageId: "m5b", text: "[[sleep:60000]]" });
    await until(() => states.at(-1)!.working, "work again");
    assert.equal((await moved.forceStop(id)).sharedWith, 0);
    await until(() => !states.at(-1)!.working, "forced stop");
    assert.deepEqual(errors, []);

    // As many files as T3 takes in one message, and one that is stored before the message, in pieces.
    const big = new Uint8Array(25 * 1024 * 1024).map((_, index) => index % 251);
    const about = { uploadId: "u1", name: "big.bin", mimeType: "application/octet-stream", sizeBytes: big.byteLength };
    const piece = (offset: number, size = 8 * 1024 * 1024) => ({ ...about, offset, data: big.slice(offset, offset + size) });
    const size = piece(0).data.byteLength;
    assert.equal(await moved.addFile(id, piece(0)), null);
    assert.equal(await moved.addFile(id, piece(size)), null);
    assert.equal(await moved.addFile(id, piece(2 * size)), null);
    const stored = await moved.addFile(id, piece(3 * size));
    assert.deepEqual({ ...stored, id: "" }, { type: "file", id: "", name: "big.bin", mimeType: "application/octet-stream", sizeBytes: big.byteLength });
    const many = Array.from({ length: 99 }, (_, index) => ({ ...file, name: `f${index}.txt` }));
    const full = { messageId: "m6", text: "", attachments: many, uploads: [stored!] };
    await assert.rejects(moved.send(id, { ...full, messageId: "m7", attachments: [...many, file] }));
    for (let time = 0; time < 2; time++) await moved.send(id, full);
    await until(async () => (await filesOf("m6")).length > 0, "message with 100 files");
    assert.deepEqual(await filesOf("m6"), [...many.map(({ name }) => name), "big.bin"]);
    await until(() => shown("m6") > 0 && !states.at(-1)!.working, "end of the turn with 100 files");
    assert.equal(shown("m6"), 1);
    assert.deepEqual(await filesOf("m7"), []);
    const kept = readdirSync(bases[1]!, { recursive: true, withFileTypes: true }).filter((entry) => entry.isFile() && entry.name.startsWith("one-") && statSync(join(entry.parentPath, entry.name)).size === big.byteLength);
    assert.equal(kept.length, 1);
    assert.ok(readFileSync(join(kept[0]!.parentPath, kept[0]!.name)).equals(big), "the pieces are the file");
    // A piece that does not fit ends the file. It then starts again.
    await assert.rejects(moved.addFile(id, { ...piece(size), uploadId: "u2" }), { code: "invalid" });
    await moved.addFile(id, { ...piece(0), uploadId: "u2" });
    await assert.rejects(moved.addFile(id, { ...piece(0), uploadId: "u2" }), { code: "invalid" });
    await assert.rejects(moved.addFile(id, { ...piece(size), uploadId: "u2" }), { code: "invalid" });
    await assert.rejects(moved.addFile(id, { ...about, uploadId: "u3", sizeBytes: 3, offset: 0, data: big.slice(0, 4) }), { code: "invalid" });
    await assert.rejects(moved.addFile(id, { ...about, uploadId: "u4", sizeBytes: 2 * 1024 ** 3 + 1, offset: 0, data: big.slice(0, 4) }));
    assert.equal(await moved.addFile(id, { ...about, uploadId: "u5", sizeBytes: 2 * 1024 ** 3, offset: 0, data: big.slice(0, 4) }), null, "T3's largest file starts");

    const lowId = linkedChatId(lowLink.environmentId, "low");
    const denied = { reason: "needs_full_access" };
    await assert.rejects(moved.send(lowId, { messageId: "m", text: "x" }), denied);
    await assert.rejects(moved.addFile(lowId, piece(0)), denied);
    await assert.rejects(moved.stop(lowId), denied);
    await assert.rejects(moved.choices(lowId), denied);
    await assert.rejects(moved.setModel(lowId, model), denied);
    await assert.rejects(moved.setPermissionMode(lowId, "full-access"), denied);
    await assert.rejects(moved.setInteractionMode(lowId, "plan"), denied);
    await assert.rejects(moved.answerApproval(lowId, { requestId: "r", decision: "accept" }), denied);
    await assert.rejects(moved.answerQuestion(lowId, { requestId: "r", answers: {} }), denied);
    await assert.rejects(moved.dismissQuestion(lowId, "r"), denied);
    await assert.rejects(moved.stop(linkedChatId(environmentId, "nothing")), { reason: "gone" });
  }, (options) => ({
    initialSettings: {
      providerInstances: {
        ...(options.initialSettings as { providerInstances: object }).providerInstances,
        turns: { driver: "acpRegistry", displayName: "Turns", enabled: true, config: { source: "local", commandPath: options.nodePath, commandArgs: [join(adapterDir, "fake/turns-agent.ts"), "turns"] } },
      },
    },
  })));

test("this computer counts too, and a weight decides between equal computers", { timeout: 240_000 }, () =>
  engines(2, async (chats, sidecars, bases) => {
    const [here, there] = chats as [LocalChat, LocalChat];
    const folder = repository(bases[0]!);
    await here.threads.create({ id: "mine", folder, title: "Here", model, permissionMode: "auto" });
    const links = linksOf(here);
    assert.deepEqual(await links.startOptions(), { projects: [], models: [], missing: [] }, "no choice without another computer");
    await there.threads.create({ id: "one", folder: repository(bases[1]!), title: "First there", model, permissionMode: "auto" });
    const { environmentId, name } = await here.computerLinks.connect((await linksOf(there).invite({ address: sidecars[1]!.httpBaseUrl, access: "full-access" })).code);
    const project = await until(async () => (await links.startOptions()).projects.find(({ computers }) => computers.length === 2), "project of both computers");
    assert.deepEqual(project.computers, [environmentId, "here"]);
    const input = { project: project.key, model: JSON.stringify([FAKE_ACCOUNT, "default"]), text: "[[say:hi]]", permissionMode: "auto" } as const;
    const own = await links.start({ ...input, chatId: crypto.randomUUID(), weights: { [environmentId]: 0 } });
    assert.ok(own.id === null);
    assert.deepEqual([own.here.model, own.here.folder.endsWith("/app")], [model, true]);
    assert.deepEqual((await here.threads.list()).map(({ id }) => id), ["mine"], "the app starts the chat, not this call");
    const other = await links.start({ ...input, chatId: crypto.randomUUID(), weights: { here: 0 } });
    assert.ok(other.id);
    assert.equal(other.name, name);
    await assert.rejects(links.start({ ...input, chatId: crypto.randomUUID(), weights: { here: 0, [environmentId]: 0 } }), { reason: "no_computer" });
    // The user's own pick needs no weight.
    const weights = { here: 0, [environmentId]: 0 };
    assert.equal((await links.start({ ...input, chatId: crypto.randomUUID(), weights, computer: environmentId })).name, name);
    assert.equal((await links.start({ ...input, chatId: crypto.randomUUID(), weights, computer: "here" })).id, null);
    await assert.rejects(links.start({ ...input, chatId: crypto.randomUUID(), computer: "other" }), { reason: "no_computer" });
  }));

test("a start takes the files, the mode, the options and a new worktree of the message box with it", { timeout: 240_000 }, (context) =>
  engines(2, async (chats, sidecars, bases) => {
    const [here, there] = chats as [LocalChat, LocalChat];
    const folder = repository(bases[0]!);
    await here.threads.create({ id: "mine", folder, title: "Here", model, permissionMode: "auto" });
    await there.threads.create({ id: "one", folder: repository(bases[1]!), title: "First there", model, permissionMode: "auto" });
    const links = linksOf(here);
    const { environmentId } = await links.connect((await linksOf(there).invite({ address: sidecars[1]!.httpBaseUrl, access: "full-access" })).code);
    const project = await until(async () => (await links.startOptions()).projects.find(({ computers }) => computers.length === 2), "project of both computers");
    assert.deepEqual(project.folders, [(await here.threads.list())[0]!.folder], "only the folder of this computer");
    const input = { project: project.key, model: JSON.stringify([FAKE_ACCOUNT, "default"]), text: "[[say:hi]]", permissionMode: "auto", computer: environmentId } as const;
    const found = async (chatId: string) => (await there.threads.list()).find(({ id }) => id === chatId)!;

    const plain = crypto.randomUUID();
    const file = { name: "note.txt", mimeType: "text/plain", data: new TextEncoder().encode("inside") };
    await links.start({ ...input, chatId: plain, interactionMode: "plan", options: { effort: "high" }, attachments: [file] });
    const chat = await found(plain);
    assert.deepEqual([chat.interactionMode, chat.model.options, chat.worktreePath], ["plan", { effort: "high" }, null]);
    const names = async (chatId: string) => (await there.media.attachments(chatId)).map(({ name }) => name);
    assert.deepEqual(await names(plain), ["note.txt"]);

    const [known, unknown] = [crypto.randomUUID(), crypto.randomUUID()];
    execFileSync("git", ["branch", "release"], { cwd: join(bases[1]!, "app") });
    await links.start({ ...input, chatId: known, worktree: { baseRef: "release" } });
    assert.ok((await found(known)).worktreePath, "its own worktree there");
    // The other computer does not have this branch, so its default branch is the base, as in T3.
    await links.start({ ...input, chatId: unknown, worktree: { baseRef: "only-here" } });
    assert.ok((await found(unknown)).worktreePath);

    // The answer of the message was lost, and the repeat brings the file again.
    let lose = true;
    const command = T3Connection.prototype.command;
    context.mock.method(T3Connection.prototype, "command", async function (this: T3Connection, ...args: Parameters<typeof command>) {
      if (args[0].type === "message.dispatch" && lose) throw new LocalChatError("disconnected", "The test stops the message.");
      return command.apply(this, args);
    });
    const again = { ...input, text: "", chatId: crypto.randomUUID(), attachments: [file], worktree: {} };
    await assert.rejects(links.start(again), { code: "disconnected" });
    lose = false;
    await links.start(again);
    assert.ok((await found(again.chatId)).worktreePath);
    assert.deepEqual(await names(again.chatId), ["note.txt"]);
    assert.equal((await there.threads.list()).length, 5, "no second chat");
  }));

test("a start whose answer was lost goes on in the same chat, and never on another computer", { timeout: 240_000 }, (context) =>
  engines(2, async (chats, sidecars, bases) => {
    const [here, there] = chats as [LocalChat, LocalChat];
    await here.threads.create({ id: "mine", folder: repository(bases[0]!), title: "Here", model, permissionMode: "auto" });
    await there.threads.create({ id: "one", folder: repository(bases[1]!), title: "First there", model, permissionMode: "auto" });
    const links = linksOf(here);
    const { environmentId } = await links.connect((await linksOf(there).invite({ address: sidecars[1]!.httpBaseUrl, access: "full-access" })).code);
    const project = await until(async () => (await links.startOptions()).projects.find(({ computers }) => computers.length === 2), "project of both computers");
    // This computer may do the work too, but the linked one is preferred.
    const input = { project: project.key, model: JSON.stringify([FAKE_ACCOUNT, "default"]), text: "[[say:hi]]", permissionMode: "auto", weights: { [environmentId]: 1e9 } } as const;
    let failure: LocalChatError["code"] | null = null;
    let blocked = "message.dispatch";
    const command = T3Connection.prototype.command;
    context.mock.method(T3Connection.prototype, "command", async function (this: T3Connection, ...args: Parameters<typeof command>) {
      if (args[0].type === blocked && failure) throw new LocalChatError(failure, "The test stops the message.");
      return command.apply(this, args);
    });
    const titles = async () => (await there.threads.list()).map(({ title }) => title);

    failure = "refused";
    const [removed, never] = [crypto.randomUUID(), crypto.randomUUID()];
    await assert.rejects(links.start({ ...input, chatId: removed }), { code: "refused" });
    await until(async () => (await titles()).length === 1, "removal of the empty chat");
    blocked = "thread.create";
    await assert.rejects(links.start({ ...input, chatId: never }), { code: "refused" });
    blocked = "message.dispatch";

    failure = "disconnected";
    const chatId = crypto.randomUUID();
    await assert.rejects(links.start({ ...input, chatId }), { code: "disconnected" });
    failure = null;
    const started = await links.start({ ...input, chatId, weights: { [environmentId]: 0 } });
    assert.equal(started.id, linkedChatId(environmentId, chatId));
    assert.equal((await titles()).length, 2, "the repeat goes on in the same chat");

    failure = "disconnected";
    const lost = { ...input, chatId: crypto.randomUUID() };
    await assert.rejects(links.start(lost), { code: "disconnected" });
    failure = null;
    await sidecars[1]!.stop();
    await assert.rejects(links.start(lost), { reason: "offline" });
    // T3 refused these two, so no chat waits there and this computer can take them.
    for (const chatId of [removed, never]) assert.equal((await links.start({ ...input, chatId })).id, null);
  }));

test("after a restart, a repeated start goes on in its chat, and without that computer it starts by load as in T3", { timeout: 240_000 }, (context) =>
  engines(2, async (chats, sidecars, bases) => {
    const [here, there] = chats as [LocalChat, LocalChat];
    await here.threads.create({ id: "mine", folder: repository(bases[0]!), title: "Here", model, permissionMode: "auto" });
    await there.threads.create({ id: "one", folder: repository(bases[1]!), title: "First there", model, permissionMode: "auto" });
    const { environmentId } = await linksOf(here).connect((await linksOf(there).invite({ address: sidecars[1]!.httpBaseUrl, access: "full-access" })).code);
    const project = await until(async () => (await linksOf(here).startOptions()).projects.find(({ computers }) => computers.length === 2), "project of both computers");
    const input = { project: project.key, model: JSON.stringify([FAKE_ACCOUNT, "default"]), text: "[[say:hi]]", permissionMode: "auto", weights: { [environmentId]: 1e9 } } as const;
    let lose = true;
    const command = T3Connection.prototype.command;
    context.mock.method(T3Connection.prototype, "command", async function (this: T3Connection, ...args: Parameters<typeof command>) {
      if (args[0].type === "message.dispatch" && lose) throw new LocalChatError("disconnected", "The test stops the message.");
      return command.apply(this, args);
    });
    const [first, second] = [crypto.randomUUID(), crypto.randomUUID()];
    for (const chatId of [first, second]) await assert.rejects(linksOf(here).start({ ...input, chatId }), { code: "disconnected" });
    lose = false;
    // The engine of this computer starts again on its own data.
    await here.close();
    await sidecars[0]!.stop();
    sidecars[0] = await startSidecar(idleOptions(bases[0]!));
    chats[0] = await openLocalChat({ httpBaseUrl: sidecars[0].httpBaseUrl, credential: sidecars[0].bootstrapToken });
    const links = linksOf(chats[0]);
    await until(async () => (await links.list()).some(({ status }) => status === "online"), "link after the restart");
    const again = await links.start({ ...input, chatId: first });
    assert.equal(again.id, linkedChatId(environmentId, first), "the same chat");
    assert.equal((await there.threads.list()).length, 3, "no second chat");
    const states: MovedChatState[] = [];
    const stopWatch = movedOf(chats[0]).watch(again.id!, (state) => states.push(state), assert.ifError);
    await until(() => JSON.stringify(states.at(-1)?.messages ?? "").includes("hi") && !states.at(-1)!.working, "answer");
    assert.equal(states.at(-1)!.messages.filter(({ role }) => role === "user").length, 1);
    stopWatch();
    await sidecars[1]!.stop();
    const other = await links.start({ ...input, chatId: second });
    assert.ok(other.id === null, "T3 keeps nothing about the lost start, so it chooses again");
  }));

test("a chat whose access was removed on the other computer refuses at once", { timeout: 240_000 }, () =>
  engines(2, async (chats, sidecars, bases) => {
    const [here, there] = chats as [LocalChat, LocalChat];
    await there.threads.create({ id: "one", folder: repository(bases[1]!), title: "First there", model, permissionMode: "auto" });
    const { code } = await linksOf(there).invite({ address: sidecars[1]!.httpBaseUrl, access: "full-access" });
    const { environmentId } = await here.computerLinks.connect(code);
    assert.equal((await linksOf(here).chats(environmentId)).length, 1);
    const access: PhoneAccessState[] = [];
    there.phoneAccess.watch((state) => access.push(state), assert.ifError);
    const guest = await until(() => access.at(-1)?.computers[0], "the computer in the list");
    await there.phoneAccess.revokeDevice(guest.id);
    await assert.rejects(linksOf(here).chats(environmentId), { reason: "not_linked" });
  }));

test("a server of a chat there is listed, and its port opens here until the setting there or the link ends", { timeout: 240_000 }, (context) =>
  engines(2, async (chats, sidecars, bases) => {
    const [here, there] = chats as [LocalChat, LocalChat];
    await there.threads.create({ id: "one", folder: repository(bases[1]!), title: "First there", model, permissionMode: "auto" });
    const { code } = await linksOf(there).invite({ address: sidecars[1]!.httpBaseUrl, access: "full-access" });
    const { environmentId } = await here.computerLinks.connect(code);
    const { id } = (await linksOf(here).chats(environmentId))[0]!;
    const moved = movedOf(here);
    assert.deepEqual(await moved.servers(id), []);
    const server = createServer((_request, response) => response.end("from there")).listen(0, "127.0.0.1");
    await once(server, "listening");
    context.after(() => server.close());
    const { port } = server.address() as AddressInfo;
    // The sandbox of the tests hides processes from T3, so the servers that it finds are a fake.
    const found = [{ port, terminal: { threadId: "one", terminalId: "t" } }, { port: 1, agent: { threadId: "two" }, terminal: null }, { port: 2, terminal: null }];
    const { subscribe } = T3Connection.prototype;
    const fake = context.mock.method(T3Connection.prototype, "subscribe", function (this: T3Connection, ...args: Parameters<typeof subscribe>) {
      if (args[0] !== "subscribeDiscoveredLocalServers") return subscribe.apply(this, args);
      queueMicrotask(() => (args[2] as (value: unknown) => void)({ servers: found.map((one) => ({ host: "localhost", url: "", processName: "node", pid: 9, ...one })) }));
      return () => {};
    });
    assert.deepEqual(await moved.servers(id), [{ port, name: "node", localPort: null }], "only the servers of this chat");
    fake.mock.restore();
    // Both engines are on this computer, so the real tunnel of T3 finds that the port answers here already.
    assert.deepEqual(await moved.openPort(id, port), { localPort: port });
    assert.equal(await (await fetch(`http://127.0.0.1:${port}`)).text(), "from there");
    await moved.closePort(id, port);
    await assert.rejects(moved.openPort(id, 0), { code: "invalid" });
    // The same without a chat.
    const links = linksOf(here);
    assert.deepEqual(await links.openPort(environmentId, port), { localPort: port });
    assert.deepEqual(await links.ports(), [], "nothing opened here, because the port answers here already");
    await assert.rejects(links.openPort(environmentId, 65_536), { code: "invalid" });
    await assert.rejects(links.openPort("", port), { code: "invalid" });

    assert.equal((await linksOf(there).changeHere({ previewTunnel: false })).previewTunnel, false);
    await assert.rejects(moved.openPort(id, port), { code: "refused", reason: "tunnel_off" });
    await assert.rejects(links.openPort(environmentId, port), { code: "refused", reason: "tunnel_off" });
    await here.computerLinks.disconnect(environmentId);
    await assert.rejects(moved.openPort(id, port), { reason: "not_linked" });
  }));

test("the open ports of a computer are in one list until each closes, also while that computer is off", async (context) => {
  const connection = { onState: () => () => {} } as unknown as T3Connection;
  const links = createComputerLinks({ connection } as Context);
  const ports = linkedEngines(connection).forwards("there");
  let open = [{ port: 5173, localPort: 49_152 }];
  context.mock.method(ports, "open", async () => open[0]!.localPort);
  context.mock.method(ports, "list", () => open);
  context.mock.method(ports, "close", (port: number) => void (open = open.filter((one) => one.port !== port)));
  assert.deepEqual(await links.openPort("there", 5173), { localPort: 49_152 });
  assert.deepEqual(await links.ports(), [{ environmentId: "there", port: 5173, localPort: 49_152 }]);
  await links.closePort("there", 5173);
  assert.deepEqual(await links.ports(), []);
});

test("a link that ended while no session was open closes its ports here", async (context) => {
  let pairing = "unreachable";
  let link = "thread_not_found";
  const call = async (method: string) => {
    if (method === WS_METHODS.peerLinksPairClient) return { type: "unsupported", reason: pairing };
    throw new LocalChatError("refused", "no", { t3Tag: "PeerLinkThreadReadError", cause: { reason: link } });
  };
  const engines = linkedEngines({ onState: () => () => {}, call } as unknown as T3Connection);
  const ports = engines.forwards("there");
  const closed = context.mock.method(ports, "closeAll");
  await assert.rejects(engines.open("there"), { reason: "offline" });
  assert.equal(closed.mock.callCount(), 0, "a computer that is only away keeps its ports");
  pairing = "refused";
  await assert.rejects(engines.open("there"), { reason: "not_linked" });
  await setImmediate();
  assert.equal(closed.mock.callCount(), 0, "a refusal keeps the ports while the link stands");
  link = "rejected";
  await assert.rejects(engines.open("there"), { reason: "not_linked" });
  await setImmediate();
  assert.equal(closed.mock.callCount(), 1);
  assert.notEqual(engines.forwards("there"), ports);
});

test("the load of a linked computer has its name and the ids that open its chats, and a computer that is away has none", async () => {
  const link = (environmentId: string, access = "full-access", status = "reachable") => ({ environmentId, access, status });
  const links = [link("studio"), link("calm"), link("away"), link("low", "auto"), link("off", "full-access", "unreachable")];
  const connection = { onState: () => () => {}, call: async () => ({ links }) } as unknown as T3Connection;
  const calm = { memory: "none", cpu: "none", io: "none", disk: "none", diskFreeBytes: null, heaviestAgents: [] };
  const agents = [{ threadId: "c1", agent: "Codex", memoryBytes: 900, cpuCores: 2 }, { threadId: null, agent: "Codex", memoryBytes: 300, cpuCores: null }];
  const opened: string[] = [];
  linkedEngines(connection).open = async (environmentId) => {
    opened.push(environmentId);
    if (environmentId === "away") throw new LocalChatError("disconnected", "no", { reason: "offline" });
    const hostPressure = environmentId === "calm" ? calm : { ...calm, cpu: "severe", heaviestAgents: agents };
    const config = { environment: { label: "Studio", platform: {} }, settings: { environmentName: "" }, hostPressure };
    return { connection: { call: async () => config }, shell: { threads: () => [{ id: "c1", title: "Tune" }, { id: "c2", title: "Other" }] } } as never;
  };
  const id = linkedChatId("studio", "c1");
  const [loaded, ...others] = await createComputerLinks({ connection } as unknown as Context).loads();
  assert.deepEqual(others, []);
  assert.deepEqual([loaded!.environmentId, loaded!.name], ["studio", "Studio"]);
  assert.deepEqual(loaded!.load.agents.map(({ chatId }) => chatId), [id, null]);
  assert.deepEqual(loaded!.load.heavyChats, [id]);
  assert.deepEqual(loaded!.titles, { [id]: "Tune" });
  assert.deepEqual(opened.toSorted(), ["away", "calm", "studio"]);
});

test("the computer with the most free power is chosen, and one that is often off only without another", () => {
  const load = (environmentId: string, cpuUtilization: number | null, free = 8, alwaysOn = true, cpuCount = 8) => ({
    environmentId,
    alwaysOn,
    resources: { sampledAt: 0, cpuUtilization, cpuCount, availableMemoryBytes: free, totalMemoryBytes: 16 },
  });
  assert.equal(leastLoaded([load("busy", 0.8), load("free", 0.1)]), "free");
  assert.equal(leastLoaded([load("small", 0.1, 8, true, 4), load("big", 0.3, 8, true, 16)]), "big");
  assert.equal(leastLoaded([load("laptop", 0.0, 16, false), load("studio", 0.7)]), "studio");
  assert.equal(leastLoaded([load("laptop", 0.0, 16, false)]), "laptop");
  assert.equal(leastLoaded([{ ...load("free", 0.1), weight: 25 }, { ...load("preferred", 0.4), weight: 100 }]), "preferred");
  assert.equal(leastLoaded([{ ...load("never", 0.1), weight: 0 }, { ...load("wrong", 0.1), weight: NaN }, load("other", 0.9)]), "other");
  assert.equal(leastLoaded([load("unknown", null), load("full", 0.96), load("memory", 0.1, 0), { environmentId: "none", alwaysOn: true, resources: null }]), null);
});
