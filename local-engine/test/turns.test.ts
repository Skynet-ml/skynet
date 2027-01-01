/** Send with files, steer, queue, model, mode and permission changes. */
import assert from "node:assert/strict";
import { renameSync } from "node:fs";
import { after, before, test } from "node:test";
import { startTurnsChat } from "../fake/turns-chat.ts";
import { T3Connection } from "../src/connection.ts";
import type { ChatSnapshot } from "../src/index.ts";
import type { Context } from "../src/context.ts";
import type { Shell } from "../src/shell.ts";
import { DateTime } from "../src/t3.ts";
import { createForceStop, createTurns } from "../src/turns.ts";

let run: Awaited<ReturnType<typeof startTurnsChat>>;
before(async () => { run = await startTurnsChat(); });
after(() => run?.close());

type View = Awaited<ReturnType<typeof run.open>>;
const latest = (view: View): ChatSnapshot | undefined =>
  view.updates.flatMap((update) => (update.type === "snapshot" || update.type === "chat" ? [update.snapshot as ChatSnapshot] : [])).at(-1);
const queued = (view: View, count: number) => view.until(() => (latest(view)?.queued.length === count ? latest(view)!.queued : undefined), `${count} queued`);

const png = { name: "dot.png", mimeType: "image/png", data: Uint8Array.from(Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==", "base64")) };

test("an image reaches the CLI as a picture, a file as a path", async () => {
  const view = await run.open("files");
  await run.chat.turns.send("files", {
    messageId: "m1",
    text: "[[blocks]]",
    attachments: [png, { name: "הערות.txt", mimeType: "text/plain", data: new TextEncoder().encode("hello") }],
  });
  await view.ends(1);
  assert.match(view.reply(), /image\(image\/png,iVBORw0/);
  assert.match(view.reply(), /\.txt/);
  if (process.env["DUMP"]) console.log(view.reply());
  await assert.rejects(run.chat.turns.send("files", { messageId: "m2", text: "x", attachments: [{ name: "empty.txt", mimeType: "text/plain", data: new Uint8Array() }] }));
});

test("a screenshot tells the CLI which window it shows, with the text of the window", async () => {
  const view = await run.open("shot");
  const source = { app: " Notes ", title: "Plan", capturedAt: "2026-12-01T10:00:00.000Z", text: { text: "Buy oat milk", truncated: false } };
  await run.chat.turns.send("shot", { messageId: "m1", text: "[[blocks]]", attachments: [{ ...png, source }] });
  await view.ends(1);
  assert.match(view.reply(), /image\(image\/png,iVBORw0/);
  for (const part of ["Notes", "Plan", "Buy oat milk"]) assert.ok(view.reply().includes(part), `${part} is in the prompt: ${view.reply()}`);
  // T3 takes no window without an app name, and the picture still goes.
  await run.chat.turns.send("shot", { messageId: "m2", text: "[[blocks]]", attachments: [{ ...png, source: { ...source, app: " " } }] });
  await view.ends(2);
});

test("a screenshot with the elements of its window gives them to the CLI, and a tree that is too large gives the text", async () => {
  const view = await run.open("tree");
  const button = { role: "button", name: "Pay the bill", bounds: { x: 1, y: 2, width: 30, height: 40 }, children: [] };
  const tree = { imageSize: { width: 100, height: 50 }, truncated: false, root: { role: "window", name: "Plan", bounds: { x: 0, y: 0, width: 100, height: 50 }, children: [button, { role: "link", name: "Help", children: [] }] } };
  const source = { app: "Notes", title: "Plan", capturedAt: "2026-12-01T10:00:00.000Z", text: { text: "Only text", truncated: false }, tree };
  await run.chat.turns.send("tree", { messageId: "t1", text: "[[blocks]]", attachments: [{ ...png, source }] });
  await view.ends(1);
  for (const part of ["element-tree", "Pay the bill", "Help"]) assert.ok(view.reply().includes(part), `${part} is in the prompt: ${view.reply()}`);
  assert.ok(!view.reply().includes("Only text"));
  const large = { ...tree, root: { ...tree.root, children: Array.from({ length: 1_000 }, () => button) } };
  await run.chat.turns.send("tree", { messageId: "t2", text: "[[blocks]]", attachments: [{ ...png, source: { ...source, tree: large } }] });
  await view.ends(2);
  assert.ok(view.reply().includes("Only text"));
});

test("the same message id sends one message", async () => {
  const view = await run.open("same");
  for (let index = 0; index < 2; index++) await run.chat.turns.send("same", { messageId: "m1", text: "[[say:only]]", attachments: [png] });
  await view.ends(1);
  await new Promise((resolve) => setTimeout(resolve, 1_000));
  assert.equal(view.reply().match(/only/g)?.length, 1);
  assert.equal(latest(view)?.queued.length, 0);
});

test("queue: edit, cancel, and run after the turn", async () => {
  const view = await run.open("queue");
  await view.send("[[say:first]][[sleep:3000]]");
  await view.said(/first/);
  await view.send("[[say:second]]");
  await view.send("[[say:third]]");
  const [second, third] = await queued(view, 2);
  await run.chat.turns.editQueued("queue", second!.turnId, "[[say:edited]]");
  await run.chat.turns.cancelQueued("queue", third!.turnId);
  await queued(view, 1);
  await view.said(/edited/);
  await view.ends(2);
  assert.doesNotMatch(view.reply(), /second|third/);
  await assert.rejects(run.chat.turns.cancelQueued("queue", second!.turnId), { code: "refused" });
  await assert.rejects(run.chat.turns.editQueued("queue", second!.turnId, "late"), { code: "refused" });
});

test("stop holds the queue and resumeQueue runs it", async () => {
  const view = await run.open("hold");
  await view.send("[[say:first]][[sleep:60000]]");
  await view.said(/first/);
  await view.send("[[say:second]]");
  await queued(view, 1);
  await run.chat.turns.stop("hold");
  await view.ends(1);
  await view.until(() => (latest(view)?.queued[0]?.held ? true : undefined), "held");
  await new Promise((resolve) => setTimeout(resolve, 1_000));
  assert.doesNotMatch(view.reply(), /second/);
  await run.chat.turns.resumeQueue("hold");
  await view.said(/second/);
});

test("resume sends the message again after the folder was missing, then runs the held queue", async () => {
  const view = await run.open("resume");
  await view.send("[[say:first]]");
  await view.ends(1);
  assert.equal((await run.chat.turns.recovery("resume")).resumable, false);
  renameSync(run.folder, `${run.folder}-away`);
  try {
    await view.send("[[say:second]]");
    await view.ends(2);
    assert.equal((await run.chat.turns.recovery("resume")).resumable, true);
  } finally {
    renameSync(`${run.folder}-away`, run.folder);
  }
  await run.chat.turns.resume("resume");
  await view.said(/second/);
  await view.ends(3);
  assert.equal((await run.chat.turns.recovery("resume")).resumable, false);
});

test("resume runs only the held queue for a CLI that cannot continue a stopped turn", async () => {
  const view = await run.open("resume-queue");
  await view.send("[[say:first]][[sleep:60000]]");
  await view.said(/first/);
  await view.send("[[say:second]]");
  await queued(view, 1);
  await run.chat.turns.stop("resume-queue");
  await view.until(() => (latest(view)?.queued[0]?.held ? true : undefined), "held");
  const held = await run.chat.turns.recovery("resume-queue");
  assert.deepEqual([held.resumable, held.queueHeld], [false, true]);
  await run.chat.turns.resume("resume-queue");
  await view.said(/second/);
});

test("resume continues a stopped or limited turn of a CLI that can, before the held queue", async () => {
  const time = DateTime.makeUnsafe(0);
  const run = (id: string, ordinal: number, status: string) => ({
    id, ordinal, status, startedAt: status === "queued" ? null : 1, rootNodeId: null, requestedAt: time, completedAt: time, providerInstanceId: "one", providerThreadId: null, ...(status === "queued" ? { queueHeld: true } : {}),
  });
  const limit = { type: "error", status: "failed", runId: "run-1", nodeId: null, parentItemId: null, ordinal: 1, failure: { class: "usage_limit", code: null, message: "limit" }, updatedAt: time, completedAt: time };
  for (const [status, requests, resumable] of [["interrupted", [], true], ["failed", [], true], ["completed", [], false], ["interrupted", [{ status: "pending" }], false]] as const) {
    const sent: { type: string; manualContinuationOfRunId?: string }[] = [];
    const projection = {
      thread: { id: "chat", providerInstanceId: "one", pullRequests: [] },
      runs: [run("run-1", 1, status), run("run-2", 2, "queued")],
      turnItems: status === "failed" ? [limit] : [],
      attempts: [], providerTurns: [], providerThreads: [], runtimeRequests: requests, nodes: [], subagents: [],
      providerSessions: [{ id: "session", providerInstanceId: "one", status: "ready", lastError: null, capabilities: { turns: { supportsNativeResume: true } } }],
      updatedAt: time,
    };
    const connection = { call: async () => projection, command: async (command: (typeof sent)[number]) => void sent.push(command) } as unknown as T3Connection;
    const turns = createTurns({ connection, shell: {} as Shell });
    assert.equal((await turns.recovery("chat")).resumable, resumable, status);
    await turns.resume("chat");
    assert.deepEqual(sent.map((command) => command.type), status === "completed" ? ["queue.resume"] : ["message.dispatch", "queue.resume"], status);
    if (status !== "completed") assert.equal(sent[0]!.manualContinuationOfRunId, "run-1");
  }
});

test("disconnect ends the session, and the next message starts one in the same chat", async () => {
  const view = await run.open("detach");
  await view.send("[[say:before]]");
  await view.ends(1);
  assert.equal((await run.chat.turns.recovery("detach")).connected, true);
  await run.chat.turns.disconnect("detach");
  assert.equal((await run.chat.turns.recovery("detach")).connected, false);
  await view.send("[[say:after]]");
  await view.said(/after/);
});

test("restartSession ends the session and reads the CLI again", async () => {
  const view = await run.open("restart-session");
  await view.send("[[say:before]]");
  await view.ends(1);
  await run.chat.turns.restartSession("restart-session");
  assert.equal((await run.chat.turns.recovery("restart-session")).connected, false);
  await view.send("[[say:after]]");
  await view.said(/after/);
});

for (const delivery of ["steer", "restart"] as const) {
  test(`${delivery} reaches the CLI before the running turn would end`, async () => {
    const view = await run.open(delivery);
    await view.send("[[say:first]][[sleep:60000]][[say:never]]");
    await view.said(/first/);
    await view.send("[[say:second]]", delivery);
    await view.said(/second/);
    assert.doesNotMatch(view.reply(), /never/);
  });
}

test("setModel changes the model and options, and moves the chat to another account", async () => {
  const view = await run.open("model");
  await view.send("[[state]]");
  await view.said(/state=agent-a,build,small,low/);
  await view.ends(1);
  await run.chat.turns.setModel("model", { account: "turns_a", model: "large", options: { effort: "high" } });
  await view.send("[[state]]");
  await view.said(/state=agent-a,build,large,high/);
  await view.ends(2);
  await run.chat.turns.setModel("model", { account: "turns_b", model: "default" });
  await view.send("[[state]][[blocks]]");
  await view.said(/state=agent-b/);
  await view.ends(3);
  assert.equal((await run.chat.threads.list()).find((entry) => entry.id === "model")?.model.account, "turns_b");
  if (process.env["DUMP"]) console.log(view.reply());
  await assert.rejects(run.chat.turns.setModel("model", { account: "nobody", model: "x" }), { code: "refused" });
});

test("setModel to another account is refused while a turn runs", async () => {
  const view = await run.open("busy");
  await view.send("[[say:first]][[sleep:60000]]");
  await view.said(/first/);
  await assert.rejects(run.chat.turns.setModel("busy", { account: "turns_b", model: "default" }), { code: "refused" });
  await run.chat.turns.stop("busy");
});

test("setInteractionMode plan reaches the CLI and goes back", async () => {
  const view = await run.open("plan");
  await run.chat.turns.setInteractionMode("plan", "plan");
  await view.send("[[state]]");
  await view.said(/state=agent-a,plan/);
  await view.ends(1);
  await run.chat.turns.setInteractionMode("plan", "default");
  await view.send("[[state]]");
  await view.said(/state=agent-a,build/);
});

test("setInteractionMode plan is refused for a CLI without it", async () => {
  await run.chat.threads.create({ id: "noplan", folder: run.folder, title: "x", model: { account: "pi", model: "default" }, permissionMode: "approval-required" });
  await assert.rejects(run.chat.turns.setInteractionMode("noplan", "plan"), { code: "unsupported" });
});

test("setPermissionMode decides whether the CLI must ask", async () => {
  const view = await run.open("permission");
  await assert.rejects(run.chat.turns.setPermissionMode("permission", undefined as never), { code: "invalid" });
  await run.chat.turns.setPermissionMode("permission", "full-access");
  await view.send("[[tool:one]]");
  await view.said(/one=yes/);
  await view.ends(1);
  assert.equal(view.frames().some((frame) => frame.event === "pending_approval"), false);
  await run.chat.turns.setPermissionMode("permission", "approval-required");
  await view.send("[[tool:two]]");
  await run.chat.approvals.answerApproval("permission", { requestId: (await view.frame("pending_approval")).id, decision: "decline" });
  await view.said(/two=no/);
});

test("setPermissionMode keeps a stricter mode that its caller did not see", async () => {
  await run.open("unseen", "full-access");
  const mode = async () => (await run.chat.threads.list()).find((chat) => chat.id === "unseen")?.permissionMode;
  await run.chat.turns.setPermissionMode("unseen", "auto", true, "full-access");
  assert.equal(await mode(), "auto");
  await run.chat.turns.setPermissionMode("unseen", "approval-required", true);
  await run.chat.turns.setPermissionMode("unseen", "full-access", true, "auto");
  assert.equal(await mode(), "approval-required");
});

// T3's receipt tells it. A fake cannot prove that.
test("setPermissionMode with the id of a change that T3 took keeps a newer pick", async () => {
  await run.open("receipt", "approval-required");
  const pay = () => run.chat.turns.setPermissionMode("receipt", "full-access", true, "approval-required", "receipt-debt");
  const mode = async () => (await run.chat.threads.list()).find((chat) => chat.id === "receipt")?.permissionMode;
  assert.equal(await pay(), null);
  assert.equal(await mode(), "full-access");
  assert.equal(await pay(), null);
  await run.chat.turns.setPermissionMode("receipt", "approval-required", true);
  assert.equal(await pay(), "approval-required");
  assert.equal(await mode(), "approval-required");
});

test("stopSubagent refuses an unknown subagent", async () => {
  await run.open("subagent");
  await assert.rejects(run.chat.turns.stopSubagent("subagent", "nobody"), { code: "not_found" });
});

// The fake CLI has no workflow of its own, so this test answers for the engine.
test("stopSubagent stops the CLI's own workflow by its subagent", async () => {
  const calls: Array<{ tag: string; input: unknown }> = [];
  const context = {
    shell: {},
    connection: {
      call: async (tag: string, input: unknown) => {
        calls.push({ tag, input });
        return tag.endsWith("getThreadProjection")
          ? { turnItems: [{ type: "subagent", id: "card", subagentId: "sub" }], subagents: [{ id: "sub", workflow: { name: "audit" } }] }
          : {};
      },
    },
  };
  await createTurns(context as unknown as Context).stopSubagent("chat", "card");
  assert.deepEqual(calls.at(-1), { tag: "orchestration.stopWorkflow", input: { threadId: "chat", subagentId: "sub" } });
});

test("a CLI that ignores Stop is reported, and Force stop ends its turn", async () => {
  const own = await startTurnsChat();
  let connection: T3Connection | undefined;
  try {
    const view = await own.open("deaf");
    await view.send("[[say:first]][[deaf:60000]][[say:never]]");
    await view.said(/first/);
    await own.chat.turns.stop("deaf");
    // One client at a time: this one takes the place of the chat client.
    connection = await T3Connection.connect({ httpBaseUrl: own.sidecar.httpBaseUrl, credential: own.sidecar.bootstrapToken });
    const stops = createForceStop({ connection });
    let state = await stops.stopState("deaf");
    for (let tries = 0; state?.state !== "unresponsive" && tries < 100; tries++) {
      await new Promise((resolve) => setTimeout(resolve, 100));
      state = await stops.stopState("deaf");
    }
    assert.equal(state?.state, "unresponsive");
    assert.ok(Number.isFinite(Date.parse(state.requestedAt)), state.requestedAt);
    const { outcome, sharedWith } = await stops.forceStop("deaf", state.turnId);
    // T3 says "released" when the process ended before it had to kill it.
    assert.match(outcome, /^(killed|released)$/);
    assert.equal(sharedWith, 0);
    assert.equal(await stops.stopState("deaf"), null);
  } finally {
    await connection?.close();
    await own.close();
  }
});
