/** Workflows on a real server: the switch, files, a question, a paused run, a stop, and the global name `Skynet`. */
import assert from "node:assert/strict";
import { existsSync, globSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { after, before, test } from "node:test";
import { openLocalChat, type LocalChat, type WorkflowList } from "../src/index.ts";
import type { Context } from "../src/context.ts";
import { startSidecar, type Sidecar } from "../src/sidecar.ts";
import { DateTime } from "../src/t3.ts";
import { createWorkflows } from "../src/workflows.ts";
import { makeBaseDir, sidecarOptions } from "./harness.ts";

/** A webhook starts each run of these files. No step has an agent. */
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
  const server = sidecarOptions(baseDir);
  sidecar = await startSidecar(server);
  chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken, server });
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

test("the user starts a run by hand, and it shows the run that it starts itself", async () => {
  const source = `const { workflow, invoke, step } = Skynet;
const child = workflow("inner", { version: 3, payload: Schema.Struct({ size: Schema.Number }) }, Effect.fn(function* () { yield* step("count", { returns: Schema.Void }, Effect.void); }));
workflow("outer", { version: 2, payload: Schema.Struct({ size: Schema.Number }), returns: Schema.Unknown }, Effect.fn(function* ({ size }) {
  yield* invoke("deeper", child, { size });
  return size;
}));
`;
  assert.deepEqual(await chat.workflows.saveFile("outer.ts", source), { saved: true, problems: [] });
  await until(() => list!.workflows.some(({ name, version, triggers }) => name === "outer" && version === 2 && triggers.length === 0), "workflow without a trigger");
  await assert.rejects(chat.workflows.start("outer", "[1]"), { code: "refused", reason: "input" });
  await assert.rejects(chat.workflows.start("outer", '{"size":"big"}'), { code: "refused", reason: "input" });
  await assert.rejects(chat.workflows.start("absent"), (error: { code: string; reason?: string }) => error.code === "refused" && error.reason === undefined);
  await assert.rejects(chat.workflows.start("--help"), { code: "invalid" });

  const id = await chat.workflows.start("outer", '{"size":4}');
  await until(() => list!.runs.some((run) => run.id === id && run.status === "completed"), "run started by hand");
  const outer = await chat.workflows.run(id);
  assert.equal(outer.run.version, 2);
  assert.equal(outer.parent, undefined);
  assert.deepEqual(outer.children.map(({ workflow, version, parentId, status }) => [workflow, version, parentId, status]), [["inner", 3, id, "completed"]]);
  assert.ok(outer.steps.some(({ name }) => name === outer.children[0]!.parentStep));
  assert.deepEqual((await chat.workflows.run(outer.children[0]!.id)).parent, { id, title: outer.run.title });
});

test("the user sets how many skipped runs stay", async () => {
  assert.equal(await chat.workflows.skippedKept(), 500);
  assert.equal(await chat.workflows.skippedKept(20), 20);
  assert.equal(await chat.workflows.skippedKept(), 20);
  await assert.rejects(chat.workflows.skippedKept(10_001), { code: "invalid" });
});

test("a chat shows the workflows of its CLI, their script and no other agent", async () => {
  const calls: unknown[] = [];
  const at = (second: number) => Date.UTC(2026, 0, 1) + second * 1000;
  const iso = (second: number) => new Date(at(second)).toISOString();
  const entry = { prompt: "", model: null, result: null, startedAt: DateTime.makeUnsafe(at(0)), completedAt: null, updatedAt: DateTime.makeUnsafe(at(0)) };
  const workflow = {
    name: "Audit",
    phases: [{ index: 1, title: "Write" }, { index: 2, title: "Later" }],
    agents: [
      { index: 0, label: "Reader", state: "completed", phaseIndex: 0, childThreadId: "t-reader", startedAt: at(1), durationMs: 4000, result: "Two files" },
      { index: 1, label: "Old answer", state: "completed", phaseIndex: 0, cached: true },
      { index: 2, label: "Writer", state: "running", phaseIndex: 1, startedAt: at(6), prompt: "Write it" },
      { index: 3, label: "Broken", state: "failed", phaseIndex: 1, startedAt: at(6), completedAt: at(7) },
      { index: 4, label: "Ended", state: "failed", stopped: true, startedAt: at(6), completedAt: at(8) },
      { index: 5, label: "Next", state: "queued" },
    ],
    runHandles: { scriptPath: "/x/audit.js" },
  };
  const context = {
    shell: { ready: async () => {}, thread: () => ({}) },
    connection: {
      call: async (method: string, input: object) => {
        calls.push([method, input]);
        if (method.endsWith("getWorkflowScript")) return { scriptPath: "/x/audit.js", contents: "agent()", truncated: false };
        return {
          subagents: [
            { ...entry, id: "plain", status: "running", title: "Plain" },
            { ...entry, id: "w1", status: "running", title: null, workflow },
            { ...entry, id: "w2", status: "failed", title: "Old", completedAt: DateTime.makeUnsafe(at(9)), workflow: { phases: [], agents: [] } },
            // Its end also ends the agent that never told its own.
            { ...entry, id: "w3", status: "cancelled", title: "Cut", completedAt: DateTime.makeUnsafe(at(9)), workflow: { phases: [], agents: [{ index: 0, label: "Reader", state: "running", startedAt: at(2) }] } },
          ],
        };
      },
    },
  } as unknown as Context;
  const workflows = createWorkflows(context);
  assert.deepEqual(await workflows.ofChat("c"), [
    {
      id: "w3", name: "Cut", running: false, failed: false, stopped: true, startedAt: iso(0), completedAt: iso(9), phases: [], hasScript: false,
      agents: [{ name: "Reader", state: "stopped", phase: null, chatId: null, startedAt: iso(2), completedAt: iso(9), cached: false, detail: undefined }],
    },
    { id: "w2", name: "Old", running: false, failed: true, stopped: false, startedAt: iso(0), completedAt: iso(9), phases: [], agents: [], hasScript: false },
    {
      id: "w1", name: "Audit", running: true, failed: false, stopped: false, startedAt: iso(0), completedAt: null, hasScript: true,
      // The first phase has no title of its own. The last one has no agent yet, so it does not show.
      phases: [{ index: 0, title: undefined }, { index: 1, title: "Write" }],
      agents: [
        { name: "Reader", state: "completed", phase: 0, chatId: "t-reader", startedAt: iso(1), completedAt: iso(5), cached: false, detail: "Two files" },
        { name: "Old answer", state: "completed", phase: 0, chatId: null, startedAt: null, completedAt: null, cached: true, detail: undefined },
        { name: "Writer", state: "running", phase: 1, chatId: null, startedAt: iso(6), completedAt: null, cached: false, detail: "Write it" },
        { name: "Broken", state: "failed", phase: 1, chatId: null, startedAt: iso(6), completedAt: iso(7), cached: false, detail: undefined },
        { name: "Ended", state: "stopped", phase: null, chatId: null, startedAt: iso(6), completedAt: iso(8), cached: false, detail: undefined },
        { name: "Next", state: "queued", phase: null, chatId: null, startedAt: null, completedAt: null, cached: false, detail: undefined },
      ],
    },
  ]);
  assert.deepEqual(await workflows.chatScript("c", "w1"), { source: "agent()", truncated: false });
  assert.deepEqual(calls.at(-1), ["orchestration.getWorkflowScript", { threadId: "c", scriptPath: "/x/audit.js" }]);
  await assert.rejects(workflows.chatScript("c", "w2"), { code: "not_found" });
  await assert.rejects(workflows.start("x"), { code: "unsupported" });
});

test("workflows turn off again", async () => {
  assert.equal(await chat.workflows.enabled(false), false);
  await until(() => list!.workflows.length === 0, "empty list");
  assert.equal(await chat.workflows.enabled(true), true);
  await until(() => list!.workflows.length > 0, "list after the second start");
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

test("the runs about a pull request or an issue are asked by its address and its place", async () => {
  const asked: unknown[] = [];
  const context = {
    shell: { ready: async () => {}, projectIdForRepository: (host: string, repository: string) => (`${host}/${repository}` === "github.com/acme/api" ? "project-1" : undefined) },
    connection: { call: async (_: string, input: unknown) => (asked.push(input), { runs: [{ runId: "r", title: "Review", workflow: "review", status: "running", startedAt: "2026-01-01", updatedAt: "2026-01-01" }], questions: [] }) },
  } as unknown as Context;
  const workflows = createWorkflows(context);
  const url = "https://github.com/acme/api/pull/7";
  const { runs, questions } = await workflows.about(url);
  assert.deepEqual([runs.map(({ id, title }) => [id, title]), questions], [[["r", "Review"]], []]);
  const issue = ["project-1", "github", "github.com", encodeURIComponent("acme/api"), "9"].join("|");
  await workflows.about("https://github.com/acme/api/issues/9", issue);
  await workflows.about("https://github.com/other/one/pull/1");
  assert.deepEqual(asked, [
    { subject: url, pullRequest: { projectId: "project-1", host: "github.com", repository: "acme/api", number: 7 } },
    { subject: "https://github.com/acme/api/issues/9", issue: { projectId: "project-1", tracker: "github", host: "github.com", scope: "acme/api", key: "9" } },
    { subject: "https://github.com/other/one/pull/1" },
  ]);
});
