/** What an agent asks for in the chat, and the user's answers. Two fake engines on this computer; every secret here is made up. */
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { setTimeout as sleep } from "node:timers/promises";
import { T3Connection } from "../src/connection.ts";
import { openLocalChat, startSidecar, type ChatStreamEvents, type LocalChat, type Sidecar } from "../src/index.ts";
import { FAKE_ACCOUNT, letMove, makeBaseDir, sidecarOptions, watch } from "./harness.ts";

type Request = ChatStreamEvents["agent_request"];
interface Engine {
  readonly base: string;
  readonly sidecar: Sidecar;
  readonly chat: LocalChat;
  readonly raw: T3Connection;
}
let first: Engine;
let second: Engine;
const started: Sidecar[] = [];
const model = { account: FAKE_ACCOUNT, model: "default" };
const VALUE = "made-up-value-7731";
const use = (tool: string, input: object) => `[[t3:${tool} ${Buffer.from(JSON.stringify(input)).toString("base64")}]]`;

async function engine(): Promise<Engine> {
  const base = makeBaseDir();
  const sidecar = await startSidecar(sidecarOptions(base));
  started.push(sidecar);
  const { httpBaseUrl, bootstrapToken: credential } = sidecar;
  const starter = await T3Connection.connect({ httpBaseUrl, credential });
  const raw = await T3Connection.connect({ httpBaseUrl, credential: await pairingToken(starter, {}) });
  await starter.close();
  return { base, sidecar, chat: await openLocalChat({ httpBaseUrl, credential }), raw };
}

async function pairingToken({ http }: T3Connection, body: object): Promise<string> {
  const answer = await fetch(`${http.baseUrl}/api/auth/pairing-token`, {
    method: "POST",
    headers: { authorization: http.authorization, "content-type": "application/json" },
    body: JSON.stringify(body),
  });
  assert.equal(answer.status, 200, await answer.clone().text());
  return ((await answer.json()) as { credential: string }).credential;
}

function repository({ base }: Engine, name: string): string {
  const folder = join(base, name);
  mkdirSync(folder);
  const git = (...args: string[]) =>
    execFileSync("git", ["-c", "user.name=t", "-c", "user.email=t@example.invalid", ...args], {
      cwd: folder, env: { ...process.env, GIT_AUTHOR_DATE: "2026-01-01T00:00:00Z", GIT_COMMITTER_DATE: "2026-01-01T00:00:00Z" },
    });
  git("init", "-q", "-b", "main");
  writeFileSync(join(folder, "a.txt"), "one\n");
  git("add", ".");
  git("commit", "-qm", "first");
  git("remote", "add", "origin", `https://example.invalid/acme/${name}.git`);
  return folder;
}

async function open(id: string) {
  await first.chat.threads.create({ id, folder: repository(first, id), title: id, model, permissionMode: "full-access" });
  const view = watch(first.chat, id);
  return {
    ...view,
    say: (text: string) => first.chat.turns.send(id, { messageId: crypto.randomUUID(), text }),
    asked: () => view.frames().flatMap((one): Request[] => (one.event === "agent_request" ? [one.data] : [])),
    request: async (index = 0) => (await view.frame("agent_request", index)) as Request,
  };
}

/** Everything the chat got, as text: no value and no code may be in it. */
const shown = (view: { readonly updates: readonly unknown[] }) => JSON.stringify(view.updates);

before(async () => {
  [first, second] = await Promise.all([engine(), engine()]);
});
after(async () => {
  for (const one of [first, second]) {
    await one?.raw.close();
    await one?.chat.close();
  }
  for (const sidecar of started) await sidecar.stop();
});

test("a saved secret goes on in the turn, and the chat never shows it", async () => {
  const chat = await open("secret");
  await chat.say(`${use("request_secret", { label: "Deploy key", reason: "To deploy.", url: "https://example.invalid/keys" })}[[say:done]]`);
  const asked = await chat.request();
  assert.deepEqual({ ...asked, id: "" }, {
    id: "", chat_id: "secret", kind: "secret", status: "pending", answerable: true, label: "Deploy key", reason: "To deploy.", url: "https://example.invalid/keys",
  });
  assert.equal((await first.chat.requests.saveSecret("secret", asked.id, { "": VALUE })).status, "saved");
  const saved = await chat.request(1);
  assert.deepEqual([saved.id, saved.status, saved.answerable], [asked.id, "saved", false]);
  await chat.frame("turn_end");
  assert.ok(!shown(chat).includes(VALUE));
  await assert.rejects(first.chat.requests.saveSecret("secret", asked.id, { "": VALUE }), (error: Error & { reason?: string }) => {
    assert.equal(error.reason, "already_answered");
    assert.equal(error.cause, undefined);
    return !error.message.includes(VALUE);
  });
  assert.equal((await first.chat.requests.read("secret", asked.id)).status, "saved");
  await assert.rejects(first.chat.requests.read("secret", "no-such-item"), { code: "not_found" });
  chat.stop();
});

test("a request with fields takes each value, and the user can say no", async () => {
  const chat = await open("fields");
  const fields = [{ name: "email", label: "Email", secret: false }, { name: "password", label: "Password" }];
  const ask = use("request_secret", { label: "Test sign-in", reason: "To sign in.", delivery: "file", fields });
  await chat.say(`${ask}[[say:one]]`);
  const asked = await chat.request();
  assert.equal(asked.delivery, "file");
  assert.deepEqual(asked.fields, fields);
  await assert.rejects(first.chat.requests.saveSecret("fields", asked.id, { other: VALUE }), { reason: "fields_mismatch" });
  await first.chat.requests.saveSecret("fields", asked.id, { email: "a@example.invalid", password: VALUE });
  await chat.frame("turn_end");
  assert.ok(!shown(chat).includes(VALUE));

  await chat.say(`${ask}[[say:two]]`);
  const again = await chat.request(2);
  assert.equal((await first.chat.requests.declineSecret("fields", again.id)).status, "declined");
  await chat.frame("turn_end", 1);
  chat.stop();
});

test("a pasted secret goes to a private file, and a bad one does not show in the error", async () => {
  const chat = await open("pasted");
  const { file } = await first.chat.requests.storeSecret("pasted", VALUE);
  assert.equal(readFileSync(file, "utf8").trim(), VALUE);
  const long = "x".repeat(5000);
  await assert.rejects(first.chat.requests.storeSecret("pasted", long), (error: Error) => !`${error.message}${String(error.cause)}`.includes("xxxx"));
  chat.stop();
});

test("a chat that the agent starts is a link to it", async () => {
  const chat = await open("starts");
  await chat.say(`${use("create_threads", { threads: [{ prompt: "[[say:child]]", title: "Child" }] })}[[say:done]]`);
  const made = await chat.request();
  assert.deepEqual([made.kind, made.status, made.answerable], ["chat", "created", false]);
  await chat.frame("turn_end");
  // The list of chats gets the new chat a moment after the answer.
  await new Promise<void>((resolve, reject) => {
    const stop = first.chat.threads.watch((chats) => {
      if (chats.some(({ id }) => id === made.target_chat_id)) resolve(), queueMicrotask(() => stop());
    }, reject);
  });
  assert.match(JSON.stringify(await first.chat.threads.get(made.target_chat_id!)), /child/i);
  chat.stop();
});

test("a link: no, then a computer; and a move that the agent asks for", async () => {
  const chat = await open("links");
  const url = second.sidecar.httpBaseUrl;
  const ask = (clientRequestId: string) => use("t3_environment_link", { url, reason: "To run there.", requestedAccess: "read-only", clientRequestId });
  await chat.say(`${ask("a")}[[say:one]]`);
  const asked = await chat.request();
  await chat.frame("turn_end");
  assert.deepEqual([asked.kind, asked.status, asked.answerable, asked.access, asked.reason], ["link", "pending", true, "read-only", "To run there."]);
  assert.equal((await first.chat.requests.declineLink("links", asked.id)).status, "declined");
  assert.deepEqual(await first.chat.computerLinks.list(), []);

  const pending = async (key: string) => {
    await chat.say(`${ask(key)}[[say:${key}]]`);
    return chat.until(() => chat.asked().findLast(({ id, status }) => status === "pending" && id.includes(key)), key);
  };
  const waits = await pending("right-key");
  await assert.rejects(first.chat.requests.useLinked("links", waits.id, "no-such-computer"), { reason: "not_linked" });
  assert.equal((await first.chat.requests.read("links", waits.id)).status, "pending", "a mistake must not end the request");
  const { code } = await second.chat.computerLinks.invite({ address: url, access: "full-access" });
  const { environmentId } = await first.chat.computerLinks.connect(code);
  const linked = await first.chat.requests.useLinked("links", waits.id, environmentId);
  assert.deepEqual([linked.status, linked.access], ["linked", "full-access"]);
  assert.ok(!shown(chat).includes(code));
  chat.stop();

  const move = await open("move");
  const there = repository(second, "move");
  await second.chat.threads.create({ id: "move-there", folder: there, title: "there", model, permissionMode: "full-access" });
  const propose = `${use("t3_thread_handoff", { environmentId: environmentId })}[[say:proposed]]`;
  await move.say(propose);
  const proposed = await move.request();
  await move.frame("turn_end");
  assert.deepEqual([proposed.kind, proposed.status, proposed.environment_id], ["handoff", "pending", environmentId]);
  assert.equal((await first.chat.requests.declineHandoff("move", proposed.id)).status, "declined");
  // T3's no is final: the same request cannot be accepted, and the chat stays free.
  await assert.rejects(first.chat.handoff.start("move", environmentId, undefined, proposed.id), { code: "refused" });

  await move.say(propose);
  const next = await move.until(() => move.asked().findLast(({ id, status }) => status === "pending" && id !== proposed.id), "the second request");
  await first.chat.handoff.start("move", environmentId, undefined, next.id);
  assert.equal((await first.chat.requests.read("move", next.id)).status, "accepted");
  await letMove(first.chat, "move");
  for (let tries = 0; tries < 300 && !(await second.chat.threads.list()).some(({ title }) => title === "move"); tries++) await sleep(100);
  assert.ok((await second.chat.threads.list()).some(({ title }) => title === "move"));
  move.stop();
});

test("the requests of an old turn stay open, and a rewind of their turn ends them", async () => {
  const chat = await open("old");
  const { code } = await second.chat.computerLinks.invite({ address: second.sidecar.httpBaseUrl, access: "full-access" });
  const { environmentId } = await first.chat.computerLinks.connect(code);
  await chat.say("[[say:start]]");
  await chat.frame("turn_end");
  const link = use("t3_environment_link", { url: second.sidecar.httpBaseUrl, reason: "To run there.", requestedAccess: "read-only", clientRequestId: "old" });
  const report = use("t3_feedback", { kind: "bug", subject: "t3_feedback", expected: "One.", actual: "Two.", workaround: "None.", userRequested: true });
  await chat.say(`${use("t3_thread_handoff", { environmentId })}${link}${report}[[say:proposed]]`);
  await chat.frame("turn_end", 1);
  const idOf = (kind: Request["kind"]) => chat.asked().find((one) => one.kind === kind)!.id;
  const ids = { handoff: idOf("handoff"), link: idOf("link"), feedback: idOf("feedback") };
  const states = () =>
    Promise.all(Object.values(ids).map(async (id) => {
      const { status, answerable } = await first.chat.requests.read("old", id);
      return [status, answerable];
    }));
  // T3 gives a part of a chat with at most 10 messages of the user.
  for (let turn = 2; turn < 14; turn++) {
    await chat.say("[[say:more]]");
    await chat.frame("turn_end", turn);
  }
  assert.deepEqual(await states(), [["pending", true], ["pending", true], ["pending", true]]);

  const checkpoint = (await first.chat.checkpoints.list("old")).find(({ turnNumber }) => turnNumber === 1)!;
  await first.chat.checkpoints.rewind("old", { checkpointId: checkpoint.id, restoreFiles: false });
  assert.deepEqual(await states(), [["cancelled", false], ["cancelled", false], ["cancelled", false]]);
  const closed = { code: "refused", reason: "already_answered" };
  await assert.rejects(first.chat.handoff.start("old", environmentId, undefined, ids.handoff), closed);
  await assert.rejects(first.chat.requests.useLinked("old", ids.link, environmentId), closed);
  await assert.rejects(first.chat.requests.closeReport("old", ids.feedback, "send"), closed);
  chat.stop();
});

test("a report that the user asked for: T3 closes it here and sends nothing", async () => {
  const chat = await open("report");
  const texts = { kind: "bug", subject: "create_threads", expected: "One chat.", actual: "Two chats.", workaround: "None." };
  const report = (subject: string) => `${use("t3_feedback", { ...texts, subject, userRequested: true, turns: 1 })}[[say:done]]`;
  await chat.say(report("create_threads"));
  const asked = await chat.request();
  await chat.frame("turn_end");
  assert.deepEqual([asked.kind, asked.status, asked.answerable], ["feedback", "pending", true]);
  const { outline, conversation, ...shownTexts } = asked.report!;
  assert.deepEqual(shownTexts, texts);
  assert.ok(outline!.steps.length > 0 && outline!.steps.every((step) => step.text === undefined));
  assert.ok(conversation!.steps.some((step) => step.type === "user" && step.text !== undefined));

  assert.equal((await first.chat.requests.closeReport("report", asked.id, "send")).status, "cancelled", "T3 has no receiver");
  await assert.rejects(first.chat.requests.closeReport("report", asked.id, "decline"), { reason: "already_answered" });

  await chat.say(report("t3_feedback"));
  const next = await chat.until(() => chat.asked().findLast(({ id, status }) => status === "pending" && id !== asked.id), "the second report");
  assert.equal((await first.chat.requests.closeReport("report", next.id, "decline")).status, "declined");
  await assert.rejects(first.chat.requests.sendToMaker("report"), { code: "unsupported", reason: "not_supported" });
  chat.stop();
});

test("a chat that never ran has nothing for the maker of the CLI", async () => {
  const chat = await open("never-ran");
  await assert.rejects(first.chat.requests.sendToMaker("never-ran"), { code: "refused", reason: "no_session" });
  chat.stop();
});
