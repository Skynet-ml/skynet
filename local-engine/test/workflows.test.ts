/** Workflows on a real server: the switch, files, a question, a paused run, a stop, and the global name `Skynet`. */
import assert from "node:assert/strict";
import { existsSync, globSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { after, before, test } from "node:test";
import { openLocalChat, type LocalChat, type WorkflowList } from "../src/index.ts";
import type { Context } from "../src/context.ts";
import { startSidecar, type Sidecar } from "../src/sidecar.ts";
import { createWorkflows } from "../src/workflows.ts";
import { makeBaseDir, sidecarOptions } from "./harness.ts";

/** A webhook starts each run, because the client has no call that starts one. No step has an agent. */
const file = (name: string, body: string, global = "Skynet") => `const { workflow, step, ask, sleep, webhook, WebhookRequest } = ${global};
workflow("${name}", { version: 1, payload: WebhookRequest, triggers: [webhook("go")], returns: Schema.Unknown }, Effect.fn(function* () {
${body}
}));
`;

async function start(workflow: string) {
  const store = new DatabaseSync(globSync(join(baseDir, "*/statev2.sqlite"))[0]!, { readOnly: true });
  const row = store.prepare("SELECT hook_id, token FROM workflow_hooks WHERE hook_id LIKE ?").get(`%${workflow}%`) as { hook_id: string; token: string };
  store.close();
  const response = await fetch(`${sidecar.httpBaseUrl}/api/hooks/${encodeURIComponent(row.hook_id)}/${row.token}`, { method: "POST", body: "x" });
  assert.ok(response.ok, `The hook answered ${response.status}`);
}

let baseDir: string;
let sidecar: Sidecar;
let chat: LocalChat;
let list: WorkflowList | undefined;
let count: number | undefined;
let stops: Array<() => void> = [];
const checks = new Set<() => void>();

function until<T>(find: () => T | undefined | false, what: string): Promise<T> {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error(`No ${what}. Got ${JSON.stringify(list)} ${count}`)), 45_000);
    const check = () => {
      const value = find();
      if (value === undefined || value === false) return;
      clearTimeout(timer);
      checks.delete(check);
      resolve(value);
    };
    checks.add(check);
    check();
  });
}

before(async () => {
  baseDir = makeBaseDir();
  sidecar = await startSidecar(sidecarOptions(baseDir));
  chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
  const tell = () => [...checks].forEach((check) => check());
  stops = [
    chat.workflows.watch((next) => { list = next; tell(); }, (error) => assert.fail(error)),
    chat.workflows.watchCount((next) => { count = next; tell(); }, (error) => assert.fail(error)),
  ];
});
after(async () => {
  stops.forEach((stop) => stop());
  await chat?.close();
  await sidecar?.stop();
});

test("off until the user turns them on", async () => {
  assert.equal(await chat.workflows.enabled(), false);
  await until(() => list, "first list");
  assert.deepEqual(list!.runs, []);
  await until(() => count === 0, "first count");
  await assert.rejects(chat.workflows.run("x"), { code: "refused" });
  await assert.rejects(chat.workflows.saveFile("early.ts", ""), { code: "refused" });
  assert.equal(await chat.workflows.enabled(true), true);
});

const REVIEW = file("review", `
  yield* step("look", { returns: Schema.Unknown }, Effect.succeed({ files: 3 }));
  const said = yield* ask("ship", { title: "Ship it?", choices: ["yes", { value: "no", description: "Stop here.", requireReason: true }], links: [{ label: "Plan", url: "https://example.invalid/plan" }] });
  return { choice: Option.getOrThrow(said).choice };
`);

test("a file that uses the name Skynet loads, and its question goes from the list to an answer", async () => {
  assert.deepEqual(await chat.workflows.saveFile("review.ts", REVIEW), { saved: true, problems: [] });
  await until(() => list!.workflows.some(({ name }) => name === "review"), "workflow");
  const { directory, files, template } = await chat.workflows.files();
  assert.ok(existsSync(join(directory, "review.ts")));
  assert.deepEqual(files, [{ name: "review.ts", source: REVIEW, workflows: ["review"], problems: [] }]);
  assert.match(template, /= Skynet;/);

  await start("review");
  const asked = await until(() => list!.questions[0], "question");
  assert.equal(asked.title, "Ship it?");
  assert.equal(asked.body, "[Plan](<https://example.invalid/plan>)");
  assert.deepEqual(asked.choices.map(({ value, needsReason }) => [value, needsReason]), [["yes", false], ["no", true]]);
  await until(() => count === 1, "count of one");
  await assert.rejects(chat.workflows.answer(asked.runId, asked.name, "no"), "a choice that needs a reason");

  await chat.workflows.answer(asked.runId, asked.name, "no", "Not today");
  await until(() => list!.runs.some(({ id, status }) => id === asked.runId && status === "completed"), "completed run");
  await until(() => count === 0, "count of zero");
  assert.deepEqual(list!.questions, []);
  const detail = await chat.workflows.run(asked.runId);
  assert.equal(detail.run.result, "**choice:** no");
  assert.deepEqual(detail.steps.map(({ name, kind, status }) => [name, kind, status]), [["look", "step", "completed"], ["ship", "ask", "completed"]]);
  assert.equal(detail.questions[0]!.answer!.value, "no");
  assert.equal(detail.questions[0]!.answer!.reason, "Not today");
});

test("the template is a file that loads", async () => {
  const { template } = await chat.workflows.files();
  assert.deepEqual(await chat.workflows.saveFile("fresh.ts", template), { saved: true, problems: [] });
  assert.deepEqual(await chat.workflows.deleteFile("fresh.ts"), { saved: true, problems: [] });
});

test("a file changed on disk is read again, and the name T3 still works", async () => {
  const { directory } = await chat.workflows.files();
  const before = list!.filesRevision;
  writeFileSync(join(directory, "naps.ts"), file("naps", 'yield* sleep("nap", "1 hour");', "T3"));
  await until(() => list!.filesRevision !== before && list!.workflows.some(({ name }) => name === "naps"), "file from disk");
  assert.deepEqual((await chat.workflows.files()).files.map(({ name }) => name), ["naps.ts", "review.ts"]);
});

test("the user stops a run that sleeps", async () => {
  await start("naps");
  const run = await until(() => list!.runs.find(({ workflow, step }) => workflow === "naps" && step === "nap"), "sleeping run");
  const [nap] = (await chat.workflows.run(run.id)).steps;
  assert.ok(Date.parse(nap!.wakesAt!) > Date.now());
  await chat.workflows.cancel(run.id);
  await until(() => list!.runs.some(({ id, status }) => id === run.id && status === "cancelled"), "stopped run");
});

test("a paused run waits for the user and goes on after a repair", async () => {
  const { directory } = await chat.workflows.files();
  const flag = join(directory, "..", "repaired");
  const source = file("shaky", `
  yield* step("reach", { returns: Schema.Void, retry: { times: 0 } }, Effect.tryPromise(async () => { const fs = await import("node:fs"); if (!fs.existsSync(${JSON.stringify(flag)})) throw new Error("no way"); }));
  return "fine";
`);
  assert.deepEqual(await chat.workflows.saveFile("shaky.ts", source), { saved: true, problems: [] });
  await start("shaky");
  const paused = await until(() => list!.runs.find(({ workflow, status }) => workflow === "shaky" && status === "paused"), "paused run");
  assert.ok(paused.detail);
  await until(() => count === 1, "count of the paused run");
  writeFileSync(flag, "");
  await chat.workflows.resume(paused.id);
  await until(() => list!.runs.some(({ id, status }) => id === paused.id && status === "completed"), "repaired run");
});

test("a broken file is refused with its line, a bad name never leaves the adapter, and delete removes the file", async () => {
  const broken = await chat.workflows.saveFile("review.ts", "Skynet.workflow(\n  'x',\n];\n");
  assert.equal(broken.saved, false);
  assert.equal(broken.problems[0]!.line, 3);
  const { directory } = await chat.workflows.files();
  assert.equal(readFileSync(join(directory, "review.ts"), "utf8"), REVIEW);
  await assert.rejects(chat.workflows.saveFile("../x.ts", ""), { code: "invalid" });
  await assert.rejects(chat.workflows.deleteFile("x.cts"), { code: "invalid" });
  assert.equal((await chat.workflows.deleteFile("review.ts")).saved, true);
  assert.ok(!existsSync(join(directory, "review.ts")));
});

test("a run belongs to the chat of its agent, else to the chat that it is about", async () => {
  const at = (startedAt: string, runId: string) => ({ runId, startedAt });
  const context = {
    shell: { ready: async () => {}, thread: (id: string) => (id === "agent" ? { workflowRun: { runId: "own" } } : {}) },
    connection: { call: async (_: string, { subject }: { subject: string }) => ({ runs: subject === "about" ? [at("2026-01-01", "old"), at("2026-02-01", "new")] : [], questions: [] }) },
  } as unknown as Context;
  const workflows = createWorkflows(context);
  assert.equal(await workflows.runOfChat("agent"), "own");
  assert.equal(await workflows.runOfChat("about"), "new");
  assert.equal(await workflows.runOfChat("other"), null);
});
